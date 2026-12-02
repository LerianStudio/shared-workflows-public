#!/usr/bin/env bash
# install-test.sh — install + upgrade a chart into the current kube context.
# Core value over `helm template`: the API server validates every manifest
# server-side (rejects invalid/immutable/admission-failing objects), the upgrade
# path catches immutable-field breaks, and — when the cluster can pull the images —
# the workload actually has to start and pass its own probes.
#
# Two modes, chosen by whether the cluster holds registry credentials:
#
#   deep     hooks run, `--wait` holds until every pod is Ready. This is the mode
#            that catches an image tag nobody published and a liveness probe
#            pointed at an endpoint that lies.
#   shallow  --no-hooks, no waiting. Manifests are still validated server-side.
#            Used when there are no credentials to give the cluster (a fork PR).
#
# Usage:
#   install-test.sh <chart-dir> [values-file] [mode]   install + upgrade one chart
#   install-test.sh --variants <chart>                  list the chart's mode variants
#   install-test.sh --allow-class <chart>[.<mode>]      print its allow-list class, if any
#
# <chart-dir> is relative to the repository root (the baseline is read from git at
# that path). `mode` names a variant: <install values dir>/<chart>.<mode>.yaml
# replaces the chart's default install file, and the run gets its own release and
# namespace. Exit codes: 0 pass, 1 failure, 2 every manifest applied but a workload
# never became Ready (the only class an allow-list entry tagged `readiness` absorbs).
#
# Environment (all optional):
#   IT_INSTALL_VALUES_DIR   per-chart install values, layered last     (.github/configs/helm-install-values)
#   IT_BASE_VALUES_DIRS     newline-separated dirs whose <chart>.yaml is layered first, in order
#                           (.github/configs/helm-render-values; set it empty for none)
#   IT_BASE_REF             git ref of the upgrade baseline            (origin/main)
#   IT_ALLOW_FAILURE_FILE   allow-list file, named in failure hints    (.github/configs/helm-install-test-allow-failure.txt)
#   IT_PULL_SECRET          image pull Secret to create from IT_DOCKERCONFIG; empty = shallow mode
#   IT_DOCKERCONFIG         docker config holding the registry logins  ($HOME/.docker/config.json)
#   IT_NO_HOOKS=1           force shallow mode
#   IT_TIMEOUT              helm --timeout                             (600s deep, 180s shallow)
#   IT_LICENSE_KEY, IT_LICENSE_KEY_CARADHRAS   written over the quoted placeholders of the same name
#   IT_DRY_RUN=1            resolve values, build dependencies and render; touch no cluster
set -uo pipefail

IT_INSTALL_VALUES_DIR="${IT_INSTALL_VALUES_DIR:-.github/configs/helm-install-values}"
IT_BASE_VALUES_DIRS="${IT_BASE_VALUES_DIRS-.github/configs/helm-render-values}"
IT_BASE_REF="${IT_BASE_REF:-origin/main}"
IT_ALLOW_FAILURE_FILE="${IT_ALLOW_FAILURE_FILE:-.github/configs/helm-install-test-allow-failure.txt}"
IT_INSTALL_VALUES_DIR="${IT_INSTALL_VALUES_DIR%/}"

# A mode becomes part of a release name and a namespace, so it must be a DNS label.
MODE_RE='^[a-z0-9]([-a-z0-9]*[a-z0-9])?$'

usage() {
  sed -n '16,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

# ----------------- Pure helpers (sourced by test.sh) -----------------

# The default install, then one more per <install values dir>/<chart>.<mode>.yaml.
# Prints the modes only, sorted; an invalid mode name is printed too, so the install
# that follows rejects it loudly instead of the variant silently going untested.
list_variants() { # <chart>
  local c="$1" f m
  for f in "$IT_INSTALL_VALUES_DIR/$c".*.yaml; do
    [[ -f "$f" ]] || continue
    m="${f##*/}"; m="${m#"$c."}"; m="${m%.yaml}"
    printf '%s\n' "$m"
  done | LC_ALL=C sort
}

# Entry format: `<chart>[.<mode>] [class]   # reason`. A missing class (or a comment
# in its place) is `any`. A missing file means no entries. Prints the class of the
# first line naming the key exactly, or nothing.
allow_class() { # <key>
  [[ -f "$IT_ALLOW_FAILURE_FILE" ]] || return 0
  grep -vE '^[[:space:]]*(#|$)' "$IT_ALLOW_FAILURE_FILE" \
    | awk -v k="$1" '$1 == k { print (($2 == "" || $2 ~ /^#/) ? "any" : $2); exit }'
}

# Writes IT_LICENSE_KEY and IT_LICENSE_KEY_CARADHRAS over their quoted placeholders.
with_license() { # <values-file>: prints the file helm reads
  local out v n ph k
  out="$1"
  for n in IT_LICENSE_KEY IT_LICENSE_KEY_CARADHRAS; do
    ph="\"$n\""; k="${!n:-}"
    if [[ -z "$k" ]] || ! grep -qF "$ph" "$out"; then continue; fi
    v="$(<"$out")"; out="$(mktemp)"
    printf '%s\n' "${v//"$ph"/"\"$k\""}" > "$out"
  done
  echo "$out"
}

# Exit 2 marks the ONE failure class an allow-list entry tagged `readiness` may
# absorb: helm applied every manifest and `--wait` then gave up on a workload that
# never became Ready (helm says "not ready" / "context deadline exceeded" / "timed
# out waiting"). A render, admission, hook or immutable-field error exits 1, so a
# chart that only lacks a datastore in kind cannot hide a broken template behind
# that fact. A hook Job that never completes ALSO says "timed out waiting", but
# helm names the hook in the same message ("failed pre-install: ...",
# "pre-upgrade hooks failed: ..."), and that is a hook defect, not readiness.
readiness_rc() {
  grep -qE 'failed (pre|post)-(install|upgrade|rollback|delete)|hooks? failed' <<<"$1" && { echo 1; return; }
  grep -qE 'not ready|context deadline exceeded|timed out waiting' <<<"$1" && echo 2 || echo 1
}

# Validates the arguments and sets CHART_DIR, CHART, VARIANT, INSTALL_NAME, REL, NS.
parse_args() { # <chart-dir> [values-file] [mode]
  CHART_DIR="${1:-}"
  EXPLICIT_VALUES="${2:-}"
  VARIANT="${3:-}"
  if [[ -z "$CHART_DIR" ]]; then
    usage >&2; return 1
  fi
  CHART_DIR="${CHART_DIR#./}"; CHART_DIR="${CHART_DIR%/}"
  if [[ ! -f "$CHART_DIR/Chart.yaml" ]]; then
    echo "::error::$CHART_DIR/Chart.yaml does not exist (the chart directory is relative to the repository root)"
    return 1
  fi
  if [[ -n "$VARIANT" && ! "$VARIANT" =~ $MODE_RE ]]; then
    echo "::error::mode '$VARIANT' is not a DNS label (lowercase letters, digits and '-'): it names a release and a namespace"
    return 1
  fi
  if [[ -n "$EXPLICIT_VALUES" && ! -f "$EXPLICIT_VALUES" ]]; then
    echo "::error::values file $EXPLICIT_VALUES does not exist"
    return 1
  fi
  CHART="$(basename "$CHART_DIR")"
  INSTALL_NAME="${CHART}${VARIANT:+.$VARIANT}"   # the install values file and the label in messages
  REL="${CHART}${VARIANT:+-$VARIANT}"
  NS="it-${REL}"            # release namespace (helm -n); also created
}

# Values: an explicit argument replaces everything. Otherwise each base values dir's
# <chart>.yaml goes on first (the render gate's vetted sample values), and the
# install-specific file is layered on top rather than replacing them, so neither
# file has to repeat the other. That file trims a chart to fit a single-node
# cluster, or picks which supported topology the gate installs.
resolve_values() {
  local install_file candidate dir
  VARGS=()
  if [[ -n "$EXPLICIT_VALUES" ]]; then
    VARGS=(-f "$EXPLICIT_VALUES"); echo "  values (explicit): $EXPLICIT_VALUES"
    return 0
  fi
  install_file="${IT_INSTALL_VALUES_DIR}/${INSTALL_NAME}.yaml"
  if [[ -n "$VARIANT" && ! -f "$install_file" ]]; then
    echo "::error::[$INSTALL_NAME] variant values file $install_file does not exist"; return 1
  fi
  while IFS= read -r dir; do
    dir="${dir%/}"; [[ -z "$dir" ]] && continue
    candidate="${dir}/${CHART}.yaml"
    if [[ -f "$candidate" ]]; then
      VARGS+=(-f "$(with_license "$candidate")"); echo "  values: $candidate"
    else
      echo "  values: $candidate (absent)"
    fi
  done <<< "$IT_BASE_VALUES_DIRS"
  if [[ -f "$install_file" ]]; then
    VARGS+=(-f "$(with_license "$install_file")"); echo "  values: $install_file"
  else
    echo "  values: $install_file (absent)"
  fi
  [[ ${#VARGS[@]} -eq 0 ]] && echo "  values: none — installing with chart defaults"
  return 0
}

# IT_PULL_SECRET names the image pull Secret to create in every namespace this run
# touches, built from the runner's docker config. Its absence — or a runner that
# never logged in, which is what a fork PR gets — means there is nothing to pull
# private images with, so the run degrades to manifest validation rather than
# failing for the wrong reason.
select_mode() {
  PULL_SECRET="${IT_PULL_SECRET:-}"
  DOCKERCONFIG="${IT_DOCKERCONFIG:-$HOME/.docker/config.json}"
  [[ -f "$DOCKERCONFIG" ]] || PULL_SECRET=""
  if [[ -n "$PULL_SECRET" && "${IT_NO_HOOKS:-0}" != "1" ]]; then
    MODE=deep
    HOOKS=()
    WAIT=(--wait)
    TIMEOUT="${IT_TIMEOUT:-600s}"
  else
    MODE=shallow
    # Hook Jobs (migrations/bootstrap) pull private images and need real backing
    # services, so without credentials they never complete.
    HOOKS=(--no-hooks)
    WAIT=()
    TIMEOUT="${IT_TIMEOUT:-180s}"
  fi
}

is_library() { grep -qiE '^type:[[:space:]]*["'"'"']?library' "$1/Chart.yaml"; }

# ----------------- Cluster helpers -----------------

# A `--wait` timeout says nothing about which pod refused to start. Without this
# dump the only way to tell an unpublished image from a probe pointed at the wrong
# path is to reproduce the whole run locally.
diagnose() {
  for x in "$NS" $TARGETS; do
    kubectl get pods -n "$x" -o wide 2>/dev/null | tail -n +1
    while IFS= read -r pod; do
      [[ -z "$pod" ]] && continue
      echo "--- describe $x/$pod ---"
      kubectl describe pod "$pod" -n "$x" 2>/dev/null | sed -n '/Events:/,$p' | head -20
      # --previous first: a CrashLoopBackOff pod is between restarts as often as
      # not, and the live container's log is then empty or a fresh boot — the run
      # that actually failed is the previous one.
      #
      # Read from the head in both cases, and never with --tail: a runtime that
      # panics prints the cause first and unwinds for pages after, so the last N
      # lines are the middle of a stack trace. --tail truncates server-side, before
      # head ever sees the output, so pairing the two just discards the beginning
      # twice over.
      echo "--- logs (previous) $x/$pod ---"
      kubectl logs "$pod" -n "$x" --all-containers --previous 2>&1 | head -80
      echo "--- logs (current) $x/$pod ---"
      kubectl logs "$pod" -n "$x" --all-containers 2>&1 | head -60
    done < <(kubectl get pods -n "$x" --no-headers 2>/dev/null \
               | awk '$3 != "Running" && $3 != "Completed" {print $1}')
  done
}

fail() { # <message> [exit-code]
  echo "::error::[$INSTALL_NAME] $1"
  if [[ "${IT_DRY_RUN:-0}" != "1" ]]; then
    kubectl get events -n "$NS" --sort-by=.lastTimestamp 2>/dev/null | tail -15
    [[ "$MODE" == deep ]] && diagnose
  fi
  # These fixtures are written as charts break, not up front — nobody can guess
  # what a service needs at boot. So the failure has to say where the answer goes,
  # or the next person re-derives the whole thing from a pod log.
  cat <<HINT
::notice::[$INSTALL_NAME] If this is missing configuration rather than a chart defect:
  create ${IT_INSTALL_VALUES_DIR}/${INSTALL_NAME}.yaml with the values the
  workload needs to start. It is layered ON TOP of the base values
  (${IT_BASE_VALUES_DIRS//$'\n'/, }: <dir>/${CHART}.yaml), so only the delta belongs
  there. The describe/logs output above is what it should be derived from.
  If the chart is genuinely broken, add ${INSTALL_NAME} to
  ${IT_ALLOW_FAILURE_FILE} with a one-line reason.
HINT
  [[ "${IT_DRY_RUN:-0}" != "1" ]] && cleanup
  exit "${2:-1}"
}
# Deletion is waited on, not fired and forgotten. do_install runs straight after
# cleanup, and a namespace still Terminating rejects the create — an error this
# script suppresses, so the install would then land in a dying namespace and fail
# for a reason nobody could read from the log.
cleanup() {
  helm uninstall "$REL" -n "$NS" >/dev/null 2>&1 || true
  helm uninstall "${REL}-base" -n "$NS" >/dev/null 2>&1 || true
  for x in "$NS" $TARGETS; do
    kubectl delete ns "$x" --wait=true --timeout=120s >/dev/null 2>&1 || true
  done
  for x in "$NS" $TARGETS; do
    if kubectl get ns "$x" >/dev/null 2>&1; then
      echo "::warning::[$INSTALL_NAME] namespace $x is still present after deletion — a stuck finalizer, most likely"
    fi
  done
}
# Bring a namespace to Active, or fail. Accepting any existing namespace — which is
# what `create || get` did — lets one still in Terminating through, and helm cannot
# create resources in a namespace that is going away; the install then fails with
# something that reads like a chart defect.
ensure_ns() { # <namespace>
  local ns="$1" waited=0 phase
  while :; do
    phase=$(kubectl get ns "$ns" -o jsonpath='{.status.phase}' 2>/dev/null || true)
    case "$phase" in
      Active)      return 0 ;;
      "")          kubectl create ns "$ns" >/dev/null 2>&1 && return 0 ;;  # else lost a race; re-read
      Terminating) : ;;                                                     # wait it out
    esac
    if [ "$waited" -ge "${NS_WAIT:-120}" ]; then
      echo "::error::[$INSTALL_NAME] namespace $ns stuck in '${phase:-absent}' after ${waited}s"
      return 1
    fi
    sleep 5; waited=$((waited + 5))
  done
}

# Create the pull secret in a namespace and make it the default for every pod
# scheduled there, so no chart has to expose an imagePullSecrets value for this.
# Built from the runner's own docker config, which already holds a login for every
# registry the job authenticated to — one Secret covers GHCR and Docker Hub alike.
grant_pull() { # <namespace>
  [[ -z "$PULL_SECRET" || ! -f "$DOCKERCONFIG" ]] && return 0
  kubectl create secret generic "$PULL_SECRET" -n "$1" \
    --from-file=".dockerconfigjson=${DOCKERCONFIG}" \
    --type=kubernetes.io/dockerconfigjson >/dev/null 2>&1 || true
  kubectl patch serviceaccount default -n "$1" \
    -p "{\"imagePullSecrets\":[{\"name\":\"${PULL_SECRET}\"}]}" >/dev/null 2>&1 || true
}
# (Re)create the release namespace + every namespace the chart pins, then install.
# <release> <chart-dir> [base] — `base` selects the baseline's own values instead
# of the pull request's. Installing the baseline's chart with the PR's values is how
# a new key meets the old schema: a chart with a closed schema rejects it, the
# baseline install fails, and the upgrade test it exists for gets skipped with a
# message blaming something unrelated.
do_install() {
  local rel="$1" dir="$2" kind="${3:-pr}"
  for x in "$NS" $TARGETS; do
    ensure_ns "$x" || return 1
    grant_pull "$x"
  done
  if [[ "$kind" == base ]]; then
    helm install "$rel" "$dir" ${BASE_VARGS[@]+"${BASE_VARGS[@]}"} ${HOOKS[@]+"${HOOKS[@]}"} ${WAIT[@]+"${WAIT[@]}"} \
      -n "$NS" --timeout "$TIMEOUT" 2>&1
  else
    helm install "$rel" "$dir" ${VARGS[@]+"${VARGS[@]}"} ${HOOKS[@]+"${HOOKS[@]}"} ${WAIT[@]+"${WAIT[@]}"} \
      -n "$NS" --timeout "$TIMEOUT" 2>&1
  fi
}
deployed() { [[ "$(helm status "$1" -n "$NS" -o json 2>/dev/null | tr -d ' \n' | grep -o '"status":"[a-z]*"' | head -1)" == '"status":"deployed"' ]]; }

# `helm dependency build` needs every HTTP dependency repo registered first
# (oci:// and file:// deps don't): register each `repository: https://…` from
# Chart.yaml before building, then build with one retry (dependency fetches are
# network-flaky) and surface the real error on final failure.
build_deps() { # <chart-dir>
  local depn=0 repo_url db_out
  while IFS= read -r repo_url; do
    [[ -z "$repo_url" ]] && continue
    helm repo add "dep${depn}" "$repo_url" >/dev/null 2>&1 || true
    depn=$((depn + 1))
  done < <(grep -E 'repository:[[:space:]]*"?https?://' "$1/Chart.yaml" | grep -Eo 'https?://[^"[:space:]]+' | sort -u)
  [[ "$depn" -gt 0 ]] && helm repo update >/dev/null 2>&1
  db_out="$(helm dependency build "$1" 2>&1)" \
    || db_out="$(helm dependency update "$1" 2>&1)" \
    || { echo "$db_out" | tail -8 | sed 's/^/    /'; return 1; }
}

# Charts pin their own namespaces (namespaceOverride / global.namespace), so
# resources land there regardless of `-n` — and some charts even span MORE than one.
# Create EVERY namespace the render references instead of fighting it; the release
# itself lives in $NS.
render_targets() { # <chart-dir> [base]
  local dir="$1" kind="${2:-pr}" out
  if [ "$kind" = base ]; then
    out=$(helm template "$REL" "$dir" ${BASE_VARGS[@]+"${BASE_VARGS[@]}"} ${HOOKS[@]+"${HOOKS[@]}"} -n "$NS" 2>/dev/null)
  else
    out=$(helm template "$REL" "$dir" ${VARGS[@]+"${VARGS[@]}"} ${HOOKS[@]+"${HOOKS[@]}"} -n "$NS" 2>/dev/null)
  fi
  printf '%s' "$out" | awk '/^  namespace:/{gsub(/"/,"",$2); print $2}' | awk 'NF' | sort -u | grep -vxF "$NS"
}

# Dry run: render once and list what would be applied — kinds and names only, never
# the manifests, which carry the license and any credential in the values.
dry_run_report() {
  local out
  if ! out="$(helm template "$REL" "$CHART_DIR" ${VARGS[@]+"${VARGS[@]}"} ${HOOKS[@]+"${HOOKS[@]}"} -n "$NS" 2>&1)"; then
    printf '%s\n' "$out" | grep -iE 'error' | head -5 | sed 's/^/    /'
    fail "helm template failed"
  fi
  echo "  would apply (release $REL, namespace $NS):"
  printf '%s\n' "$out" | awk '
    /^---/ { kind = ""; inmeta = 0; next }
    /^kind:/ { kind = $2 }
    /^metadata:/ { inmeta = 1; next }
    inmeta && /^  name:/ { gsub(/"/, "", $2); if (kind != "") print "    " kind "/" $2; inmeta = 0 }
    /^[^ ]/ && !/^metadata:/ { inmeta = 0 }
  ' | sort -u
  if git cat-file -e "${IT_BASE_REF}:${CHART_DIR}/Chart.yaml" 2>/dev/null; then
    echo "  baseline: ${IT_BASE_REF}:${CHART_DIR} exists — the upgrade from it would run"
  else
    echo "  baseline: not on ${IT_BASE_REF} — the upgrade from it would be skipped"
  fi
  echo "===== [$INSTALL_NAME] DRY RUN OK ====="
}

# ----------------- Install + upgrade -----------------

run() { # <chart-dir> [values-file] [mode]
  parse_args "$@" || exit 1
  TARGETS=""                # every distinct namespace the chart's manifests reference (created too)
  MODE=shallow
  resolve_values || exit 1
  select_mode
  if [[ "${IT_DRY_RUN:-0}" == "1" ]]; then echo "  mode: $MODE (dry run: no cluster)"; else echo "  mode: $MODE"; fi

  # Library charts are not installable.
  if is_library "$CHART_DIR"; then
    echo "::notice::$CHART is a library chart — skipping install test."
    exit 0
  fi

  echo "===== [$INSTALL_NAME] dependency build ====="
  build_deps "$CHART_DIR" || fail "helm dependency build failed"

  if [[ "${IT_DRY_RUN:-0}" == "1" ]]; then
    dry_run_report
    exit 0
  fi

  TARGETS="$(render_targets "$CHART_DIR" | tr '\n' ' ')"
  echo "  namespaces: $NS${TARGETS:+ + $TARGETS}"

  cleanup  # idempotent: clear any stale release/namespace from a prior aborted run

  # ---- 1. Fresh install of the PR chart (server-side manifest validation) ----
  echo "===== [$INSTALL_NAME] install (PR) ====="
  out="$(do_install "$REL" "$CHART_DIR")" \
    || { printf '%s\n' "$out"; fail "helm install failed (invalid manifest / admission / hook / never Ready)" "$(readiness_rc "$out")"; }
  printf '%s\n' "$out"
  deployed "$REL" || fail "release not in deployed state"
  n=0; for x in "$NS" $TARGETS; do n=$((n + $(kubectl get all -n "$x" --no-headers 2>/dev/null | wc -l))); done
  echo "  created $n objects"
  [[ "$n" -gt 0 ]] || fail "install produced no objects"

  # ---- 2. Upgrade the PR chart in place (upgrade code path) ----
  # Same values on purpose: a no-change upgrade still re-renders and re-applies
  # (new revision, STATUS deployed). Forcing a value change is unsafe — a strict
  # root-closed schema rejects an injected podAnnotations key.
  echo "===== [$INSTALL_NAME] upgrade (PR -> PR) ====="
  if ! out="$(helm upgrade "$REL" "$CHART_DIR" ${VARGS[@]+"${VARGS[@]}"} ${HOOKS[@]+"${HOOKS[@]}"} ${WAIT[@]+"${WAIT[@]}"} -n "$NS" --timeout "$TIMEOUT" 2>&1)" || ! deployed "$REL"; then
    printf '%s\n' "$out"; fail "in-place upgrade failed" "$(readiness_rc "$out")"
  fi

  # Free the PR release before the baseline so only ONE release is ever installed at
  # a time — two full installs of a subchart-heavy chart exhaust a single-node kind
  # cluster's memory. The baseline reuses the same (chart-pinned) namespace.
  cleanup

  # ---- 3. Real upgrade path: baseline -> PR, when the chart exists on the baseline ----
  # A variant upgrades only from the same variant: with no file on the baseline it has none.
  if [[ -n "$VARIANT" ]] && ! git cat-file -e "${IT_BASE_REF}:${IT_INSTALL_VALUES_DIR}/${INSTALL_NAME}.yaml" 2>/dev/null; then
    echo "  (variant not on ${IT_BASE_REF} — skipping baseline upgrade)"
  elif git cat-file -e "${IT_BASE_REF}:${CHART_DIR}/Chart.yaml" 2>/dev/null; then
    echo "===== [$INSTALL_NAME] upgrade (${IT_BASE_REF} -> PR) ====="
    BASE_DIR="$(mktemp -d)/$CHART"; mkdir -p "$BASE_DIR"
    # <ref>:<path> archives the chart directory's contents at the archive root, so
    # no --strip-components has to guess how deep the charts directory is.
    git archive "${IT_BASE_REF}:${CHART_DIR}" | tar -x -C "$BASE_DIR" 2>/dev/null

    # The baseline is installed with the values as they exist on the baseline ref,
    # taken from git rather than the working tree so a values file the PR added or
    # edited does not reach the old chart. No file there means no -f, which is
    # right: that is how the chart was rendered there.
    BASE_VALUES_DIR="$(mktemp -d)"
    BASE_VARGS=()
    local i=0 src dir
    local -a srcs=()
    while IFS= read -r dir; do
      dir="${dir%/}"; [[ -n "$dir" ]] && srcs+=("${dir}/${CHART}.yaml")
    done <<< "$IT_BASE_VALUES_DIRS"
    srcs+=("${IT_INSTALL_VALUES_DIR}/${INSTALL_NAME}.yaml")
    for src in "${srcs[@]}"; do
      i=$((i + 1))
      if git cat-file -e "${IT_BASE_REF}:${src}" 2>/dev/null; then
        git show "${IT_BASE_REF}:${src}" > "${BASE_VALUES_DIR}/${i}.yaml"
        BASE_VARGS+=(-f "$(with_license "${BASE_VALUES_DIR}/${i}.yaml")")
        echo "  baseline values: ${IT_BASE_REF}:${src}"
      fi
    done
    [[ ${#BASE_VARGS[@]} -eq 0 ]] && echo "  baseline values: none on ${IT_BASE_REF} — installing the baseline with chart defaults"

    # Same retry the PR chart's build gets above: a dependency fetch is network
    # flaky, and the baseline half has no more business failing the run for that
    # than the PR half does.
    build_deps "$BASE_DIR" >/dev/null \
      || fail "baseline dependency build from ${IT_BASE_REF} failed, so the upgrade path went untested"

    # The baseline can pin a namespace the PR chart no longer renders, and TARGETS was
    # derived from the PR chart alone. Both installs share $TARGETS, so it holds the
    # union and cleanup still sees them all.
    BASE_TARGETS="$(render_targets "$BASE_DIR" base | tr '\n' ' ')"
    for t in $BASE_TARGETS; do
      case " $TARGETS " in *" $t "*) ;; *) TARGETS="${TARGETS:+$TARGETS }$t" ;; esac
    done
    [[ -n "$BASE_TARGETS" ]] && echo "  baseline namespaces: $BASE_TARGETS"

    # A baseline that cannot install is never "unrelated": it is this chart on the
    # baseline, and the leg that would have caught an immutable-field or namespace
    # break does not run without it. A chart genuinely broken there belongs in the
    # allow-list, which the hint names, not in a message nobody reads.
    #
    # The two ways the baseline can fail are reported apart: `helm install` exiting
    # non-zero, and a release that installed but never reached `deployed`.
    if ! base_out="$(do_install "${REL}-base" "$BASE_DIR" base 2>&1)"; then
      printf '%s\n' "$base_out" | tail -20 | sed 's/^/    /'
      fail "baseline install from ${IT_BASE_REF} failed, so the upgrade path went untested" "$(readiness_rc "$base_out")"
    fi
    if ! deployed "${REL}-base"; then
      helm status "${REL}-base" -n "$NS" 2>&1 | tail -20 | sed 's/^/    /'
      fail "baseline install from ${IT_BASE_REF} reported success but the release never reached deployed, so the upgrade path went untested"
    fi
    if ! out="$(helm upgrade "${REL}-base" "$CHART_DIR" ${VARGS[@]+"${VARGS[@]}"} ${HOOKS[@]+"${HOOKS[@]}"} ${WAIT[@]+"${WAIT[@]}"} -n "$NS" --timeout "$TIMEOUT" 2>&1)" || ! deployed "${REL}-base"; then
      printf '%s\n' "$out"; fail "upgrade from ${IT_BASE_REF} failed (immutable-field break?)" "$(readiness_rc "$out")"
    fi
    echo "  ${IT_BASE_REF} -> PR upgrade OK"
  else
    echo "  (new chart — not on ${IT_BASE_REF}; skipping baseline upgrade)"
  fi

  echo "===== [$INSTALL_NAME] OK ====="
  cleanup
}

main() {
  case "${1:-}" in
    --variants)    [[ -n "${2:-}" ]] || { usage >&2; exit 1; }; list_variants "$2" ;;
    --allow-class) [[ -n "${2:-}" ]] || { usage >&2; exit 1; }; allow_class "$2" ;;
    -h|--help)     usage ;;
    ""|-*)         usage >&2; exit 1 ;;
    *)             run "$@" ;;
  esac
}

# Sourced (by test.sh) it only defines the functions.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
