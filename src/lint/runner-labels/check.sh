#!/usr/bin/env bash
# Fails on a runner that org variables alone cannot move.
#   FILES                comma-separated files to check (empty = every workflow and action.yml)
set -uo pipefail

if [ -n "${FILES:-}" ]; then
  files=$(printf '%s\n' "$FILES" | tr ',' '\n' | sed '/^$/d')
else
  files=$(find . -path ./node_modules -prune -o \( -path './.github/workflows/*.yml' -o -name action.yml \) -type f -print | sed 's|^\./||' | sort)
fi
count=$(printf '%s\n' "$files" | sed '/^$/d' | wc -l | tr -d ' ')
echo "::group::Files analyzed by runner-labels check (${count})"
printf '%s\n' "$files" | sed '/^$/d; s/^/  - /'
echo "::endgroup::"

line_re='^([[:space:]]*)(runs-on|([a-z0-9_]+_)?runner_type):[[:space:]]*([^[:space:]#].*)$'
expr_re='^\$\{\{[[:space:]]*(.*[^[:space:]])[[:space:]]*\}\}$'
# Expressions allow spaces inside brackets, and property names are case-insensitive.
quote="[\"']"
var_re="^vars(\\.[A-Za-z0-9_]+|\\[[[:space:]]*${quote}[A-Za-z0-9_]+${quote}[[:space:]]*\\])\$"
fallback_re="^VARS(\\.FALLBACK_RUNNERS|\\[[[:space:]]*${quote}FALLBACK_RUNNERS${quote}[[:space:]]*\\])\$"
with_re='^([[:space:]]*)with:[[:space:]]*(#.*)?$'
matrix_re='^matrix\.[A-Za-z0-9_.-]+$'
# An optional leading term sends public repositories to their own variable.
public_re="^\\([[:space:]]*github\\.event\\.repository\\.visibility[[:space:]]*==[[:space:]]*${quote}public${quote}[[:space:]]*&&[[:space:]]*vars\\.[A-Za-z0-9_]+[[:space:]]*\\)[[:space:]]*\\|\\|[[:space:]]*(.+)\$"
# A term inside the chain may be skipped for public repositories, so a self-hosted
# pool never serves them even when PUBLIC_RUNNERS is unset.
private_re="^\\([[:space:]]*github\\.event\\.repository\\.visibility[[:space:]]*!=[[:space:]]*${quote}public${quote}[[:space:]]*&&[[:space:]]*(vars\\.[A-Za-z0-9_]+)[[:space:]]*\\)\$"

# An inline array passes when one top-level member is exactly `self-hosted`: GitHub
# then picks only a self-hosted runner, whatever the other members are (a
# `${{ matrix.* }}` label included). Members are split on commas outside quotes,
# so `self-hosted` inside a quoted expression is not a member. Inside double quotes
# a backslash escapes the next character, as in YAML: `\"` does not close the member.
array_problem() {
  local inner=${1#[} member="" quote="" char i
  local -a members=()
  inner=${inner%]}
  for ((i = 0; i < ${#inner}; i++)); do
    char=${inner:i:1}
    if [ "$quote" = '"' ] && [ "$char" = "\\" ]; then
      member+=${inner:i:2}; i=$((i + 1)); continue
    elif [ -n "$quote" ]; then
      [ "$char" = "$quote" ] && quote=""
    elif [ "$char" = '"' ] || [ "$char" = "'" ]; then
      quote=$char
    elif [ "$char" = "," ]; then
      members+=("$member"); member=""; continue
    fi
    member+=$char
  done
  members+=("$member")
  for member in "${members[@]}"; do
    member=${member#"${member%%[![:space:]]*}"}; member=${member%"${member##*[![:space:]]}"}
    if [[ $member =~ ^\"(.*)\"$ || $member =~ ^\'(.*)\'$ ]]; then member=${BASH_REMATCH[1]}; fi
    [ "$member" = "self-hosted" ] && return
  done
  echo "runner array without a self-hosted member"
}

# Prints why a runs-on value fails, or nothing when it passes.
runs_on_problem() {
  local value=$1 inner term last guarded=""
  local -a terms
  value=${value%\"}; value=${value#\"}; value=${value%\'}; value=${value#\'}

  if [[ $value == \[* ]]; then
    array_problem "$value"; return
  fi
  if ! [[ $value =~ $expr_re ]]; then
    echo "literal runner label"; return
  fi

  inner=${BASH_REMATCH[1]}
  [[ $inner =~ $matrix_re ]] && return
  [[ $inner =~ $public_re ]] && inner=${BASH_REMATCH[1]}

  IFS='|' read -r -a terms <<< "${inner//||/|}"
  for term in "${terms[@]}"; do
    term=${term#"${term%%[![:space:]]*}"}; term=${term%"${term##*[![:space:]]}"}
    guarded=""
    if [[ $term =~ $private_re ]]; then term=${BASH_REMATCH[1]}; guarded=1; fi
    if ! [[ $term =~ $var_re ]]; then
      echo "'${term}' is not an org variable"; return
    fi
    last=$term
  done
  if [ -n "$guarded" ]; then echo "the chain ends in a term skipped for public repositories"; return; fi
  [[ $(printf '%s' "$last" | tr '[:lower:]' '[:upper:]') =~ $fallback_re ]] || echo "the chain does not end in vars.FALLBACK_RUNNERS"
}

signing_re="secrets(\\.|\\[[[:space:]]*[\"'])($(grep -v '^#' "$(dirname "$0")/signing-secrets.txt" | paste -sd'|'))([^A-Za-z0-9_]|\$)"
signing_ok_re="^\\\$\\{\\{[[:space:]]*(vars\\.(GITOPS|RELEASE_SUMMARY)_RUNNERS[[:space:]]*\\|\\|[[:space:]]*)?vars\\.RELEASE_RUNNERS[[:space:]]*\\|\\|[[:space:]]*vars\\.FALLBACK_RUNNERS[[:space:]]*\\}\\}\$"

violations=0
while IFS= read -r file; do
  [ -f "$file" ] || continue
  # A job that references a signing secret runs on GitHub-hosted runners, never on Blacksmith.
  while IFS=: read -r sline svalue; do
    svalue=${svalue%%[[:space:]]#*}; svalue=${svalue#"${svalue%%[![:space:]]*}"}; svalue=${svalue%"${svalue##*[![:space:]]}"}
    [[ $svalue =~ $signing_ok_re ]] && continue
    echo "::error file=${file},line=${sline}::A job that holds a signing secret must run on \${{ vars.RELEASE_RUNNERS || vars.FALLBACK_RUNNERS }} (an internal-network job leads with vars.GITOPS_RUNNERS or vars.RELEASE_SUMMARY_RUNNERS): ${svalue}"
    violations=$((violations + 1))
  done < <(re=$signing_re awk '
    function flush() { if (hit && ro != "") print ro; hit = 0; ro = "" }
    /^jobs:/ { injobs = 1; next }
    /^[^[:space:]#]/ { flush(); injobs = 0 }
    injobs && /^  [A-Za-z0-9_-]+:[[:space:]]*$/ { flush() }
    injobs && /^    runs-on:/ { v = $0; sub(/^    runs-on:[[:space:]]*/, "", v); ro = NR ":" v }
    injobs && tolower($0) ~ tolower(ENVIRON["re"]) { hit = 1 }
    END { flush() }' "$file")
  line_num=0
  with_indent=-1
  while IFS= read -r line || [ -n "$line" ]; do
    line_num=$((line_num + 1))
    # Track the `with:` block a line sits in: a runner input is only an argument there.
    if [[ $line =~ ^([[:space:]]*)[^[:space:]#] ]] && [ "${#BASH_REMATCH[1]}" -le "$with_indent" ]; then
      with_indent=-1
    fi
    if [[ $line =~ $with_re ]]; then
      with_indent=${#BASH_REMATCH[1]}
      continue
    fi
    [[ $line =~ $line_re ]] || continue
    key=${BASH_REMATCH[2]}
    value=${BASH_REMATCH[4]}
    # Drop a trailing comment and the spaces before it.
    value=${value%%[[:space:]]#*}
    value=${value%"${value##*[![:space:]]}"}
    # A block scalar header (`>-`, `|`) means the value starts on the next line, which is not read.
    [[ $value =~ ^[\>\|][-+0-9]*$ ]] && continue

    if [ "$key" = "runs-on" ]; then
      problem=$(runs_on_problem "$value")
      [ -z "$problem" ] && continue
      echo "::error file=${file},line=${line_num}::Runner not resolved through org variables (${problem}): ${value}. Use \${{ vars.<SIZE>_RUNNERS || vars.FALLBACK_RUNNERS }}; a job that needs the internal network uses its own variable (GITOPS_RUNNERS, DEPLOYED_ENV_RUNNERS, UNGOLIANT_RUNNERS)."
    elif [ "$with_indent" -ge 0 ]; then
      echo "::error file=${file},line=${line_num}::${key} is deprecated and ignored: remove it, the runner comes from org variables."
    else
      continue
    fi
    violations=$((violations + 1))
  done < "$file"
done <<< "$files"

if [ "$violations" -gt 0 ]; then
  echo "::error::Found $violations runner(s) not resolved through org variables. Every job must be switchable by changing org variables alone."
  exit 1
fi
echo "Every runner resolves through org variables."
