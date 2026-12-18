#!/usr/bin/env bash
# Usage: values-key-hits.sh <values.yaml> <required block> <key>
#
# Lists the lines of a values.yaml whose key name is <key>, at any depth, each with the dotted
# path of its parents resolved from the indentation, and says whether that path is <required
# block>.<key>. Block-style YAML only: block scalars (| and >) are skipped, and so are flow
# collections ({...} and [...]) even when they span lines, so a key set in flow style is not
# found and a "key:" inside a block scalar is not a key. The required block uses the schema's
# notation: "(root)" for the top level, "name[]" for array items, "<any>" for any key.
# YAML aliases (*anchor) and merge keys (<<:) are not resolved.
#
# When the required block path holds "<any>" or "[]", a default under it covers one entry or one
# list item at most: the rule applies to the entries the release adds, and Helm replaces a list
# wholesale. Such a hit is never reported as setting the key, only as a default for one entry.
#
# Prints nothing when no line matches. Otherwise at most 5 hits (the lines under the required
# block first), each as "<line number>:<line>" followed by an indented line with its path, and a
# line with the count of the name matches that are not shown. Needs only awk (POSIX).
set -euo pipefail

values=${1:?values.yaml}
block=${2:?required block}
key=${3:?key}

awk -v blk="$block" -v want="$key" '
BEGIN {
  sq = "\047"; depth = 0; bs = -1; fl = 0; n = 0
  req = (blk == "(root)") ? want : blk "." want
  many = (index(blk, "<any>") > 0 || index(blk, "[]") > 0)
}
function trim(s) { sub(/^[ \t]+/, "", s); sub(/[ \t]+$/, "", s); return s }
# Net count of opening minus closing brackets, quotes ignored (flow collections are skipped anyway).
function brackets(s,   i, c, d) {
  d = 0
  for (i = 1; i <= length(s); i++) {
    c = substr(s, i, 1)
    if (c == "{" || c == "[") d++
    else if (c == "}" || c == "]") d--
  }
  return d
}
function join(   i, p) {
  p = ""
  for (i = 1; i <= depth; i++) {
    if (seg[i] == "[]") p = p "[]"
    else p = (p == "" ? "" : p ".") seg[i]
  }
  return p
}
# The path equals the required one, with "<any>" in the required path standing for any name.
function same(path, r,   a, b, na, nb, i) {
  na = split(path, a, ".")
  nb = split(r, b, ".")
  if (na != nb) return 0
  for (i = 1; i <= na; i++) if (b[i] != "<any>" && a[i] != b[i]) return 0
  return 1
}
# Position of the colon that ends a key (followed by a space or the end of the line), 0 if none.
function colon(s,   i, c, q, len) {
  len = length(s)
  c = substr(s, 1, 1)
  if (c == "\"" || c == sq) {
    q = index(substr(s, 2), c)
    if (q == 0) return 0
    i = q + 2
    while (substr(s, i, 1) == " ") i++
    if (substr(s, i, 1) == ":" && (i == len || substr(s, i + 1, 1) ~ /[ \t]/)) return i
    return 0
  }
  if (index("#{}[],&*!|>%@`", c) > 0) return 0
  for (i = 1; i <= len; i++) {
    if (substr(s, i, 1) == ":" && (i == len || substr(s, i + 1, 1) ~ /[ \t]/)) return i
  }
  return 0
}
/^[ \t]*$/ || /^[ \t]*#/ { next }
{
  line = $0
  match(line, /^ */)
  ind = RLENGTH
  if (bs >= 0) { if (ind > bs) next; bs = -1 }
  if (fl > 0) { fl += brackets(line); if (fl < 0) fl = 0; next }
  if (line ~ /^(---|\.\.\.)/) { depth = 0; next }
  rest = substr(line, ind + 1)
  while (rest ~ /^-([ \t]|$)/) {
    while (depth > 0 && ((seg[depth] == "[]" && col[depth] >= ind) || (seg[depth] != "[]" && col[depth] > ind))) depth--
    depth++; seg[depth] = "[]"; col[depth] = ind
    rest = substr(rest, 2)
    match(rest, /^[ \t]*/)
    ind += 1 + RLENGTH
    rest = substr(rest, RLENGTH + 1)
  }
  pos = colon(rest)
  if (pos == 0) {
    # A plain value (a list item, a continuation line) or the start of a flow collection.
    if (rest ~ /^[{[]/) { fl = brackets(rest); if (fl < 0) fl = 0 }
    next
  }
  name = trim(substr(rest, 1, pos - 1))
  if (name ~ /^".*"$/ || name ~ ("^" sq ".*" sq "$")) name = substr(name, 2, length(name) - 2)
  val = trim(substr(rest, pos + 1))
  while (depth > 0 && col[depth] >= ind) depth--
  depth++; seg[depth] = name; col[depth] = ind
  if (val ~ /^[|>][-+0-9]*([ \t]+#.*)?$/) bs = ind
  else if (val ~ /^[{[]/) { fl = brackets(val); if (fl < 0) fl = 0 }
  if (name == want) {
    n++
    path[n] = join()
    ok[n] = same(path[n], req)
    txt[n] = NR ":" (length(line) > 200 ? substr(line, 1, 200) "..." : line)
  }
}
END {
  shown = 0
  for (pass = 1; pass <= 2; pass++) {
    for (i = 1; i <= n && shown < 5; i++) {
      if ((pass == 1) != (ok[i] == 1)) continue
      shown++
      print txt[i]
      if (ok[i] && many) print "  -> path `" path[i] "`: chart default for one entry only; does not cover entries or list items the release values set"
      else if (ok[i]) print "  -> path `" path[i] "`: sets `" want "` under `" blk "`"
      else print "  -> path `" path[i] "`: not under `" blk "`, it does not set the required key"
    }
  }
  if (n > shown) print "(" n - shown " more name matches not shown)"
}
' "$values"
