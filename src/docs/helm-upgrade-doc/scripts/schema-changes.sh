#!/usr/bin/env bash
set -euo pipefail

# Usage: schema-changes.sh OLD_SCHEMA NEW_SCHEMA
#
# Prints one markdown bullet per change in what a chart's values.schema.json lets an
# operator set, or nothing when that did not change. A missing or empty file stands for
# "no schema". Helm validates release values against this file on every install and
# upgrade, so a release that changes only the schema still changes the chart's contract.
#
# Reported, per values path (schema `properties` nesting, `[]` for array items):
#   - names added to or removed from a `propertyNames` enum, also inside anyOf/oneOf
#   - `propertyNames` patterns added or removed (anyOf/oneOf alternatives)
#   - a `propertyNames` restriction introduced or lifted ("no longer restricts" only when the new block
#     has no `propertyNames` and does not set `additionalProperties: false`, otherwise the neutral
#     line); a `propertyNames` rule whose names and patterns cannot be read is reported only as
#     changed: a node with any keyword besides enum, pattern, anyOf and oneOf (for example $ref,
#     allOf, not, const, maxLength, format), a top-level enum or pattern next to anyOf/oneOf, or an
#     anyOf/oneOf member that is true, {}, a $ref or has neither enum nor pattern
#   - `additionalProperties: false` added to or removed from a block both schemas have ("now accepts
#     keys its schema does not declare" only when the new block has no `propertyNames`, otherwise
#     the neutral key-rule line)
#   - keys declared under `properties` added or removed (outermost path only)
#   - values added to or removed from an `enum` of allowed values; an `enum` added to a key the
#     old schema already had (the key now allows only those values), or removed from one (the key
#     no longer restricts its values); when a const or an anyOf/oneOf/allOf member with an enum or
#     const is involved, the enum is empty, a $ref sits at the key in either schema, or the key
#     changes between a scalar and an array (enum moved into items), only "changed which values it
#     accepts" is reported
#   - keys added to a `required` array of a block the old schema already had: a release fails
#     `helm upgrade` unless the chart values.yaml or the release values set them (a release value
#     of null removes the chart default)
# Rules under if/then/else, not, anyOf/oneOf, contains or dependencies are conditional or negated,
# so `required` and value enums there are not reported (propertyNames alternatives inside are).
# Values under default, examples, const and enum are data, not schema, and are never read as rules.
# A $ref (also at the root, or on a parent block) hides what a block holds behind a definition this
# script does not follow: under such a path the key, additionalProperties, propertyNames,
# required and enum lines are not printed as added or lifted, only as changed (or not at all).
# Everything else in the schema reaches the guide only through its raw diff.
# Valid JSON never makes this script fail: a node that cannot be indexed reads as absent.

old_file=${1:?old schema file}
new_file=${2:?new schema file}

read_schema() {
  if [ -s "$1" ]; then cat "$1"; else echo 'null'; fi
}

jq -rn \
  --argjson cap 40 \
  --slurpfile o <(read_schema "$old_file") \
  --slurpfile n <(read_schema "$new_file") '
  # Schema path -> values path: properties.a.properties.b -> a.b, items -> [],
  # additionalProperties -> <any>; anyOf/oneOf/allOf (and their index), if/then/else are transparent.
  def vpath:
    reduce .[] as $s ({out: [], take: false, skip: false};
      if .take then .out += [$s | tostring] | .take = false
      elif .skip then .skip = false
      elif $s == "properties" or $s == "patternProperties" then .take = true
      elif $s == "anyOf" or $s == "oneOf" or $s == "allOf" then .skip = true
      elif $s == "items" then
        (if (.out | length) > 0 then .out[(.out | length) - 1] += "[]" else .out = ["[]"] end)
      elif $s == "additionalProperties" then .out += ["<any>"]
      elif $s == "definitions" or $s == "$defs" then .out = ["#" + $s] | .take = true
      else . end)
    | .out | join(".");

  # True when a schema path goes through a keyword that makes what it holds conditional or negated
  # (if/then/else, not, anyOf/oneOf, contains, dependencies): a `required` or `enum` there is not an
  # unconditional rule on the values, so it is not reported.
  def conditional:
    (reduce .[] as $s ({take: false, skip: false, c: false};
      if .take then .take = false
      elif .skip then .skip = false
      elif $s == "properties" or $s == "patternProperties" or $s == "definitions" or $s == "$defs" then .take = true
      elif $s == "dependentSchemas" or $s == "dependencies" then .c = true | .take = true
      elif $s == "anyOf" or $s == "oneOf" then .c = true | .skip = true
      elif $s == "allOf" then .skip = true
      elif $s == "if" or $s == "then" or $s == "else" or $s == "not" or $s == "contains" then .c = true
      else . end)) | .c;

  # True when a schema path goes through a keyword that holds data (default, examples, const, enum):
  # what is under it is a value, not a rule. A property named "default" is still schema.
  def in_data:
    (reduce .[] as $s ({take: false, d: false};
      if .d then .
      elif .take then .take = false
      elif $s == "properties" or $s == "patternProperties" or $s == "definitions" or $s == "$defs" or $s == "dependentSchemas" or $s == "dependencies" then .take = true
      elif $s == "default" or $s == "examples" or $s == "const" or $s == "enum" then .d = true
      else . end)) | .d;

  # getpath that reads null when an intermediate node is a boolean, string, number or array that
  # cannot take the key.
  def sget($p): try getpath($p) catch null;

  # True when the last element of a schema path is a property (or definition) name, not a keyword:
  # a property literally named "properties" or "additionalProperties" is a name.
  def is_name:
    (reduce .[] as $s ({take: false, skip: false, name: false};
      if .take then .take = false | .name = true
      elif .skip then .skip = false | .name = false
      elif $s == "properties" or $s == "patternProperties" or $s == "definitions" or $s == "$defs" or $s == "dependentSchemas" or $s == "dependencies" then .take = true | .name = false
      elif $s == "anyOf" or $s == "oneOf" or $s == "allOf" then .skip = true | .name = false
      else .name = false end)) | .name;

  def under_property_names: any(.[]; . == "propertyNames");

  # Paths under definitions/$defs are not values paths: their changes reach the guide through the raw diff.
  def visible: startswith("#") | not;

  # Object nodes whose path ends in the keyword $kw (not a property that happens to carry that name).
  def keyword_paths($kw):
    [paths(objects) | select(length > 0 and .[-1] == $kw and (is_name | not))];

  # { "<values path>": {names: [...], patterns: [...], nodes: [...]} } for every propertyNames node.
  def accepted:
    . as $root
    | reduce (keyword_paths("propertyNames") | map(select((conditional | not) and (in_data | not)))[]) as $p ({};
        ($root | getpath($p)) as $pnode
        | ($p[:-1] | vpath) as $k
        # An anyOf/oneOf member that is true, {}, a $ref, or an object with neither enum nor pattern
        # (maxLength, type, not...) can accept names the others do not list: the rule is not readable,
        # so no name or pattern is taken from it.
        | ([$pnode.anyOf, $pnode.oneOf | arrays | .[]]
            | any(. == true or ((type == "object") and (has("$ref") or ((has("enum") or has("pattern")) | not))))) as $open
        # A node with any keyword besides enum/pattern/anyOf/oneOf ($ref, allOf, not, const, maxLength,
        # format...), or a top-level enum/pattern next to anyOf/oneOf, is not read either.
        | (((($pnode | keys) - ["enum", "pattern", "anyOf", "oneOf"]) | length) > 0
            or ((($pnode | has("enum")) or ($pnode | has("pattern"))) and (($pnode | has("anyOf")) or ($pnode | has("oneOf"))))) as $bad
        | ($open or $bad) as $open
        | if ($k | visible) and $pnode != {} then
            .[$k].bad = ((.[$k].bad // false) or $bad)
            | .[$k].names += (if $open then [] else [($pnode.enum[]?), ($pnode.anyOf, $pnode.oneOf | .[]? | objects | .enum[]?) | tostring] end)
            | .[$k].patterns += (if $open then [] else [($pnode.pattern?), ($pnode.anyOf, $pnode.oneOf | .[]? | objects | .pattern?) | strings] end)
            | .[$k].nodes += [$pnode]
          else . end);

  # No name and no pattern could be read from the propertyNames rule.
  def unreadable: (.bad // false) or ((.names | length) == 0 and (.patterns | length) == 0);

  # { "<values path>": {pnames, apf} }: pnames when a block carries a propertyNames keyword of any kind (an
  # object, false...), apf when it sets additionalProperties to false, in any position (conditional too).
  def keyrules:
    . as $root
    | reduce ([paths(objects) | select((under_property_names | not) and (in_data | not))][]) as $p ({};
        ($root | getpath($p)) as $node
        | ($p | vpath) as $k
        | if ($k | visible) then
            (if ($node | has("propertyNames")) and (($p + ["propertyNames"]) | is_name | not) then .[$k].pnames = true else . end)
            | (if ($node | has("additionalProperties")) and $node.additionalProperties == false and (($p + ["additionalProperties"]) | is_name | not) then .[$k].apf = true else . end)
          else . end);

  # Print each line once, in order.
  def dedupe: reduce .[] as $l ([]; if any(.[]; . == $l) then . else . + [$l] end);

  # Every values path that has a schema node (a block the schema describes).
  def vnodes: [""] + [paths(objects) | select(in_data | not) | vpath | select(visible)] | unique;

  # { "<values path>": true } for every block that sets additionalProperties to false.
  def strict:
    . as $root
    | reduce ([paths(. == false) | select(length > 0 and .[-1] == "additionalProperties" and (is_name | not) and (conditional | not) and (in_data | not))][]) as $p ({};
        ($p[:-1] | vpath) as $k
        | if ($k | visible) then .[$k] = true else . end);

  # Values paths declared under `properties`.
  def declared:
    [paths(objects) | select(length > 1 and .[-2] == "properties" and (under_property_names | not) and (in_data | not)) | vpath | select(visible)] | unique;

  # { "<values path>": [allowed values] } for every value enum outside propertyNames.
  def allowed:
    . as $root
    | reduce ([paths(arrays) | select(length > 0 and .[-1] == "enum" and (under_property_names | not) and (conditional | not) and (.[:-1] | in_data | not))][]) as $p ({};
        ($p[:-1] | vpath) as $k
        | if ($k | visible) then .[$k] += [$root | getpath($p)[] | tojson] else . end);

  # { "<values path>": true } for every block with a const or an enum anywhere in its schema nodes
  # (also inside anyOf/oneOf/allOf members and conditionals): a value rule that `allowed` does not
  # read, so a change from or to it is not a restriction added or lifted.
  def valued:
    . as $root
    | reduce ([paths(objects) | select((under_property_names | not) and (in_data | not))][]) as $p ({};
        ($root | getpath($p)) as $node
        | if ($node | has("const")) or (($node.enum? // null) | type) == "array" then
            ($p | vpath) as $k
            | if ($k | visible) then .[$k] = true else . end
          else . end);

  # { "<values path>": {ref, arr} } over every schema node of that values path (also anyOf/oneOf/allOf
  # members): ref when one holds a $ref, arr when one is an array (type array or items).
  def traits:
    . as $root
    | reduce ([paths(objects) | select((under_property_names | not) and (in_data | not))][]) as $p ({};
        ($root | getpath($p)) as $node
        | ($p | vpath) as $k
        | if ($k | visible) then
            .[$k] = ((.[$k] // {ref: false, arr: false})
              | .ref = (.ref or ($node | has("$ref")))
              | .arr = (.arr or ($node | has("items")) or ($node.type? == "array") or ((($node.type? | type) == "array") and ($node.type | any(. == "array")))))
          else . end);

  # Every values path that holds a $ref (the root included): what sits at or under it is described
  # by the referenced definition, which this script does not follow.
  def refpaths:
    [(if type == "object" and has("$ref") then "" else empty end),
     (paths(objects) as $p | select(($p | under_property_names | not) and ($p | in_data | not))
       | select(getpath($p) | has("$ref")) | ($p | vpath) | select(visible))] | unique;

  # True when $k is $r or under it (strictly: only under it).
  def at_or_under($r): . == $r or $r == "" or startswith($r + ".") or startswith($r + "[");
  def under_ref($refs): . as $k | any($refs[]; . as $r | $k | at_or_under($r));
  def below_ref($refs): . as $k | any($refs[]; . as $r | $k != $r and ($k | at_or_under($r)));

  # Drop paths whose parent is in the same list: a new block is reported once, not per leaf.
  def outermost: . as $all | map(select(. as $x | any($all[]; . as $p | $p != $x and ($x | startswith($p + ".") or startswith($p + "["))) | not));

  def shown: if . == "" then "(root)" else . end;

  def fmt: map("`\(.)`") | (if length > $cap then .[:$cap] + ["and \(length - $cap) more"] else . end) | join(", ");

  ($o[0]) as $old | ($n[0]) as $new
  | if $old == null and $new == null then empty
    elif $old == null then "- The chart now ships a values.schema.json file: Helm validates release values against it on install and upgrade"
    elif $new == null then "- The chart no longer ships a values.schema.json file: Helm stops validating release values"
    else ([
      ($new | keyrules) as $nkr
      | ($old | accepted) as $oa | ($new | accepted) as $na
      | ($old | vnodes) as $on | ($new | vnodes) as $nn
      | ([$oa, $na | keys[]] | unique) as $keys
      | (($old | refpaths) + ($new | refpaths) | unique) as $refs
      # A name a propertyNames line already reports is not repeated as a declared key.
      | [$keys[] as $k | (($na[$k].names // []) - ($oa[$k].names // []))[] | (if $k == "" then "" else "\($k)." end) + .] as $acc_new
      | [$keys[] as $k | (($oa[$k].names // []) - ($na[$k].names // []))[] | (if $k == "" then "" else "\($k)." end) + .] as $acc_gone
      | ( $keys[] as $key
          | $oa[$key] as $ob | $na[$key] as $nb | ($key | shown) as $k
          | "- `\($k)` changed the rule for which key names it accepts (see the raw diff)" as $neutral
          | if ($key | under_ref($refs)) then
              (if $ob != $nb then $neutral else empty end)
            elif $nb == null then
              (if any($nn[]; . == $key) then
                 (if ($nkr[$key].pnames // false) or ($nkr[$key].apf // false) then $neutral
                  else "- `\($k)` no longer restricts which keys it accepts" end)
               else empty end)
            elif $ob != null and ($ob | unreadable) then
              (if $ob.nodes != $nb.nodes then $neutral else empty end)
            elif $ob == null then
              if ($nb | unreadable) then
                $neutral
              elif ($nb.names | length) == 0 then
                "- `\($k)` now accepts only keys matching: \($nb.patterns | fmt); any other key fails validation"
              else
                "- `\($k)` now accepts only the keys its schema lists: \($nb.names | fmt)\(if ($nb.patterns | length) > 0 then ", plus keys matching \($nb.patterns | fmt)" else "" end); any other key fails validation"
              end
            elif ($nb | unreadable) then $neutral
            else
              (($nb.names - $ob.names) | select(length > 0) | "- `\($k)` now accepts: \(fmt)"),
              (($ob.names - $nb.names) | select(length > 0) | "- `\($k)` no longer accepts: \(fmt) (values that still set them fail validation)"),
              (($nb.patterns - $ob.patterns) | select(length > 0) | "- `\($k)` now accepts keys matching: \(fmt)"),
              (($ob.patterns - $nb.patterns) | select(length > 0) | "- `\($k)` no longer accepts keys matching: \(fmt)")
            end ),
        ( ($old | strict) as $os | ($new | strict) as $ns
          | ([$os, $ns | keys[]] | unique)[] as $key
          | select(any($on[]; . == $key) and any($nn[]; . == $key))
          | select($key | under_ref($refs) | not)
          | ($key | shown) as $k
          | (if ($ns[$key] // false) and (($os[$key] // false) | not) then "- `\($k)` now rejects keys its schema does not declare"
             elif ($os[$key] // false) and (($ns[$key] // false) | not) then
               (if ($nkr[$key].pnames // false) then "- `\($k)` changed the rule for which key names it accepts (see the raw diff)"
                else "- `\($k)` now accepts keys its schema does not declare" end)
             else empty end) ),
        ( (($new | declared) - ($old | declared) - $acc_new) | map(select(below_ref($refs) | not)) | outermost | select(length > 0) | "- Keys the schema now declares: \(fmt)" ),
        ( (($old | declared) - ($new | declared) - $acc_gone) | map(select(below_ref($refs) | not)) | outermost | select(length > 0) | "- Keys the schema no longer declares: \(fmt)" ),
        ( ($new | paths(arrays) | select(length > 0 and .[-1] == "required" and (under_property_names | not) and (conditional | not) and (in_data | not))) as $p
          | select(($old | sget($p[:-1]) | type) == "object")
          | ($p[:-1] | vpath) as $k
          | select($k | visible)
          | select($k | under_ref($refs) | not)
          | ($old | sget($p)) as $oreq
          | (($new | getpath($p) | map(tostring)) - (if ($oreq | type) == "array" then ($oreq | map(tostring)) else [] end)) as $add
          | select($add | length > 0)
          | "- `\($k | shown)` now requires: \($add | fmt) (a release fails validation unless the chart values.yaml or the release values set them; a release value of null removes the chart default)" ),
        ( ($old | allowed) as $oe | ($new | allowed) as $ne
          | ($old | valued) as $ov | ($new | valued) as $nv
          | ($old | traits) as $ot | ($new | traits) as $nt
          | ([$oe, $ne | keys[]] | unique)[] as $key
          | ($key | shown) as $l
          | "- `\($l)` changed which values it accepts (see the raw diff)" as $neutral
          # The key must have a schema node at both versions (a key added or dropped with its block is
          # a declared-keys line), and its enum must differ.
          | select(any($on[]; . == $key) and any($nn[]; . == $key))
          | select($oe[$key] != $ne[$key])
          # An enum behind a $ref, or moved between a scalar and an array item, is not a restriction
          # added or lifted: the values path may still accept the same values.
          | if (($key | under_ref($refs)) or ($ot[$key].ref // false) or ($nt[$key].ref // false) or (($ot[$key].arr // false) != ($nt[$key].arr // false))) then $neutral
            elif $ne[$key] != null then
              if $oe[$key] == null then
                (if ($ne[$key] | length) == 0 or ($ov[$key] // false) then $neutral
                 else ($ne[$key] | "- `\($l)` now allows only: \(fmt); any other value fails validation") end)
              else
                (($ne[$key] - $oe[$key]) | select(length > 0) | "- `\($l)` now allows: \(fmt)"),
                (($oe[$key] - $ne[$key]) | select(length > 0) | "- `\($l)` no longer allows: \(fmt) (values that still use them fail validation)")
              end
            else
              (if ($nv[$key] // false) then $neutral else "- `\($l)` no longer restricts its values to a fixed list" end)
            end )
    ] | dedupe | .[]) end'
