#!/usr/bin/env bash
set -euo pipefail

# Usage: schema-changes.sh OLD_SCHEMA NEW_SCHEMA
#
# Prints one markdown bullet per change in what a chart's values.schema.json lets an
# operator set, or nothing when that did not change. A missing or empty file stands for
# "no schema". Helm validates release values against this file on every install and
# upgrade, so a release that changes only the schema still changes the chart's contract.
#
# Reported, per values path (schema `properties` nesting, `[]` for array items; the root, `(root)`,
# follows the same rules as a nested block):
#   - names added to or removed from a `propertyNames` enum, also inside anyOf
#   - `propertyNames` patterns added or removed (anyOf alternatives)
#   - a `propertyNames` restriction introduced or lifted ("no longer restricts" only when the new block
#     has no `propertyNames`, no `additionalProperties: false` in any position, no
#     `unevaluatedProperties: false`, no `maxProperties: 0` and no other shape that can reject a key:
#     a `not`, a `const` or `enum` on the block, a `then`, `else` or allOf member that rejects every
#     value (false, `not: {}`, `enum: []`...), a non-empty anyOf or oneOf whose members all do, a
#     `type` without "object", a property schema under properties that rejects every value (the same
#     shapes), a false subschema under patternProperties or dependentSchemas, an additionalProperties
#     or unevaluatedProperties that holds a `not`; otherwise
#     the neutral line); a
#     `propertyNames` rule whose names and patterns cannot be read is reported only as changed. JSON
#     Schema applies every keyword and every allOf member together, so the rule is read only when it
#     is one enum, one pattern or an anyOf of those: unreadable is a node with any keyword besides
#     enum, pattern and anyOf (for example $ref, allOf, not, const, maxLength, format, oneOf), a node
#     with both enum and pattern, a top-level enum or pattern next to anyOf, an anyOf member that is
#     true or an object other than a single enum or a single pattern ({}, a $ref, an extra keyword;
#     a false member matches nothing and is skipped), and more than one
#     `propertyNames` on the same values path, a `propertyNames: false` included (two allOf members, or
#     the block and an allOf member; a propertyNames under a conditional is not counted).
#     Names and patterns read from an anyOf are listed once each. A name change is printed only when no
#     removed name matches a new pattern, no added name matches an old pattern, and every added name
#     passes the other key limits of the block (an unconditional `additionalProperties: false` that
#     declares it, and nothing else); otherwise the neutral line. A propertyNames inside another
#     propertyNames is not a rule on a values path; a property named propertyNames is a name.
#     An added pattern, and a rule introduced, follow the same key-limit check
#   - `additionalProperties: false` added to or removed from a block both schemas have ("now accepts
#     keys its schema does not declare" only when the new block has no `propertyNames`, no
#     `additionalProperties: false` under a conditional (if/then/else, not, anyOf/oneOf,
#     contains, dependencies/dependentSchemas), no `unevaluatedProperties: false` and no
#     `maxProperties: 0` and none of the other key limits above except a false property, which
#     rejects only a declared key; otherwise the neutral key-rule line)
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
# prefixItems, a tuple position of an items array, additionalItems and unevaluatedItems map to `[]`,
# unevaluatedProperties to `<any>`; all of them
# apply to only some items or keys, so they count as conditional below.
# Rules under if/then/else, not, anyOf/oneOf, contains or dependencies are conditional or negated,
# so `required` and value enums there are not reported (nor is a propertyNames there, which does
# not count toward "more than one propertyNames on the same values path"; anyOf alternatives
# inside a propertyNames are read).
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
  # Schema path -> values path: properties.a.properties.b -> a.b, items (also a tuple position
  # items.<n>), prefixItems (and its index), additionalItems and unevaluatedItems -> [],
  # additionalProperties and unevaluatedProperties -> <any>; anyOf/oneOf/allOf (and their index),
  # if/then/else are transparent.
  def vpath:
    reduce .[] as $s ({out: [], take: false, skip: false, idx: false};
      if .idx and ($s | type) == "number" then .idx = false
      else .idx = false
      | if .take then .out += [$s | tostring] | .take = false
      elif .skip then .skip = false
      elif $s == "properties" or $s == "patternProperties" then .take = true
      elif $s == "anyOf" or $s == "oneOf" or $s == "allOf" then .skip = true
      elif $s == "items" or $s == "prefixItems" or $s == "additionalItems" or $s == "unevaluatedItems" then
        (if (.out | length) > 0 then .out[(.out | length) - 1] += "[]" else .out = ["[]"] end)
        | (if $s == "items" or $s == "prefixItems" then .idx = true else . end)
      elif $s == "additionalProperties" or $s == "unevaluatedProperties" then .out += ["<any>"]
      elif $s == "definitions" or $s == "$defs" then .out = ["#" + $s] | .take = true
      else . end end)
    | .out | join(".");

  # True when a schema path goes through a keyword that makes what it holds conditional or negated
  # (if/then/else, not, anyOf/oneOf, contains, dependencies) or that applies to only some items or keys
  # (prefixItems, additionalItems, unevaluatedItems, unevaluatedProperties): a `required` or `enum` there
  # is not a rule on every value of its values path, so it is not reported. A tuple position (items.<n>)
  # applies to one item only, so it is conditional too.
  def conditional:
    (reduce .[] as $s ({take: false, skip: false, itm: false, c: false};
      if .itm and ($s | type) == "number" then .itm = false | .c = true
      elif .itm then .itm = false | if $s == "properties" or $s == "patternProperties" or $s == "definitions" or $s == "$defs" then .take = true
        elif $s == "dependentSchemas" or $s == "dependencies" then .c = true | .take = true
        elif $s == "anyOf" or $s == "oneOf" then .c = true | .skip = true
        elif $s == "allOf" then .skip = true
        elif $s == "prefixItems" then .c = true | .skip = true
        elif $s == "items" then .itm = true
        elif $s == "if" or $s == "then" or $s == "else" or $s == "not" or $s == "contains"
          or $s == "additionalItems" or $s == "unevaluatedItems" or $s == "unevaluatedProperties" then .c = true
        else . end
      elif .take then .take = false
      elif .skip then .skip = false
      elif $s == "items" then .itm = true
      elif $s == "properties" or $s == "patternProperties" or $s == "definitions" or $s == "$defs" then .take = true
      elif $s == "dependentSchemas" or $s == "dependencies" then .c = true | .take = true
      elif $s == "anyOf" or $s == "oneOf" then .c = true | .skip = true
      elif $s == "allOf" then .skip = true
      elif $s == "prefixItems" then .c = true | .skip = true
      elif $s == "if" or $s == "then" or $s == "else" or $s == "not" or $s == "contains"
        or $s == "additionalItems" or $s == "unevaluatedItems" or $s == "unevaluatedProperties" then .c = true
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

  # True when a schema path goes through the propertyNames keyword (a property named "propertyNames"
  # is a name, not the keyword).
  def under_property_names:
    (reduce .[] as $s ({take: false, skip: false, u: false};
      if .u then .
      elif .take then .take = false
      elif .skip then .skip = false
      elif $s == "properties" or $s == "patternProperties" or $s == "definitions" or $s == "$defs" or $s == "dependentSchemas" or $s == "dependencies" then .take = true
      elif $s == "anyOf" or $s == "oneOf" or $s == "allOf" or $s == "prefixItems" then .skip = true
      elif $s == "propertyNames" then .u = true
      else . end)) | .u;

  # Paths under definitions/$defs are not values paths: their changes reach the guide through the raw diff.
  def visible: startswith("#") | not;

  # Print each line once, in order.
  def dedupe: reduce .[] as $l ([]; if any(.[]; . == $l) then . else . + [$l] end);

  # Paths of every object node, the root included when it is an object (`paths` never yields the
  # empty path). A boolean, string, number or array root has no keyword to read.
  def objpaths: (if type == "object" then [[]] else [] end) + [paths(objects)];

  # Object and false nodes whose path ends in the keyword $kw (not a property that happens to carry
  # that name). A false node is a schema too: propertyNames false rejects every key.
  def keyword_paths($kw):
    [paths(type == "object" or . == false) | select(length > 0 and .[-1] == $kw and (is_name | not))];

  # { "<values path>": {names: [...], patterns: [...], nodes: [...]} } for every propertyNames node.
  def accepted:
    . as $root
    | reduce (keyword_paths("propertyNames") | map(select((conditional | not) and (in_data | not) and (.[:-1] | under_property_names | not)))[]) as $p ({};
        ($root | getpath($p)) as $pnode
        | ($p[:-1] | vpath) as $k
        # JSON Schema applies every keyword and every allOf member together, so the rule is read only
        # when it is plainly an allow-list: an enum or a pattern, or an anyOf whose members are each
        # one enum or one pattern. Anything else (enum with pattern, oneOf, $ref, allOf, not, const,
        # maxLength, format, an anyOf member that is true or an object other than one enum or one
        # pattern, a top-level enum or pattern next to anyOf) marks the path unreadable, and so does a
        # second propertyNames node on the same values path (all of them apply). A false node has
        # nothing to read and is unreadable on its own; a false anyOf member matches nothing and is
        # skipped.
        | ($pnode | if type == "object" then . else {} end) as $pobj
        | ([$pobj.anyOf | arrays | .[]]) as $members
        | (($pnode | type) != "object"
            or (((($pobj | keys) - ["enum", "pattern", "anyOf"]) | length) > 0)
            or (($pobj | has("enum")) and ($pobj | has("pattern")))
            or ((($pobj | has("enum")) or ($pobj | has("pattern"))) and ($pobj | has("anyOf")))
            or any($members[]; . == true or ((type == "object")
                and (((keys == ["enum"] and (.enum | type) == "array") or (keys == ["pattern"] and (.pattern | type) == "string")) | not)))) as $bad
        | if ($k | visible) and $pnode != {} then
            .[$k].bad = ((.[$k].bad // false) or $bad or (((.[$k].nodes // []) | length) > 0))
            | .[$k].names += [($pobj.enum[]?), ($members[] | objects | .enum[]?) | tostring]
            | .[$k].patterns += [($pobj.pattern?), ($members[] | objects | .pattern?) | strings]
            | .[$k].nodes += [$pnode]
          else . end)
    # An unreadable path keeps no name or pattern; a readable one lists each once, in schema order.
    | map_values(if .bad then .names = [] | .patterns = [] else .names |= dedupe | .patterns |= dedupe end);

  # No name and no pattern could be read from the propertyNames rule.
  def unreadable: (.bad // false) or ((.names | length) == 0 and (.patterns | length) == 0);

  # True when a schema rejects every value: false, an empty enum, a `not` that holds {} or true, an allOf
  # with a member that rejects every value, or a non-empty anyOf or oneOf whose members all do.
  def never_valid:
    . == false
    or ((type == "object") and (
      (.not? == {}) or (.not? == true)
      or ((.enum? | type) == "array" and (.enum | length) == 0)
      or any((.allOf? | arrays | .[]); never_valid)
      or any(("anyOf", "oneOf") as $kw | .[$kw]? | arrays | select(length > 0); all(.[]; never_valid))));

  # { "<values path>": {pnames, apf, apc, apsets, uef, mp0, oth} }: pnames when a block carries a
  # propertyNames keyword of any kind (an object, false...), apf when it sets additionalProperties to
  # false, in any position (conditional too), apc when that one sits under a conditional, apsets the
  # keys declared under `properties` next to each unconditional additionalProperties false, uef for
  # unevaluatedProperties false, mp0 for maxProperties 0, pfalse the keys declared under `properties`
  # with a schema that rejects every value (never_valid: false, `not: {}`, `enum: []`...; each of them rejects
  # that one key), and oth for any other shape that can reject an
  # undeclared key: a `not`, a `const` or `enum` (a fixed list of values), a `then` or `else` that is
  # never valid (see never_valid), an allOf member that is never valid, a non-empty anyOf or oneOf whose
  # members are all never valid, a `type` without "object",
  # a false subschema under patternProperties,
  # dependentSchemas or dependencies, and an additionalProperties or unevaluatedProperties that holds
  # a `not`. The root is a block like any other.
  def keyrules:
    . as $root
    | reduce ([objpaths[] | select((under_property_names | not) and (in_data | not))][]) as $p ({};
        ($root | getpath($p)) as $node
        | ($p | vpath) as $k
        | if ($k | visible) then
            (if ($node | has("propertyNames")) and (($p + ["propertyNames"]) | is_name | not) then .[$k].pnames = true else . end)
            | (if ($node | has("additionalProperties")) and $node.additionalProperties == false and (($p + ["additionalProperties"]) | is_name | not) then .[$k].apf = true | (if ($p | conditional) then .[$k].apc = true else .[$k].apsets += [[$node.properties | objects | keys[]]] end) else . end)
            | (if ($node | has("unevaluatedProperties")) and $node.unevaluatedProperties == false and (($p + ["unevaluatedProperties"]) | is_name | not) then .[$k].uef = true else . end)
            | (if ($node | has("maxProperties")) and $node.maxProperties == 0 and (($p + ["maxProperties"]) | is_name | not) then .[$k].mp0 = true else . end)
            | (if (($node | has("not")) and (($p + ["not"]) | is_name | not))
                or any(("then", "else") as $kw | select(($p + [$kw]) | is_name | not) | $node[$kw]?; never_valid)
                or any(($node.allOf? | arrays | .[]); never_valid)
                or any(("anyOf", "oneOf") as $kw | $node[$kw]? | arrays | select(length > 0); all(.[]; never_valid))
                or (($node | has("const")) and (($p + ["const"]) | is_name | not))
                or ((($node.enum? // null) | type) == "array" and (($p + ["enum"]) | is_name | not))
                or (($node | has("type")) and (($p + ["type"]) | is_name | not)
                    and ([$node.type | if type == "array" then .[] else . end] | any(. == "object") | not))
                or any(("patternProperties", "dependentSchemas", "dependencies") as $kw
                    | select(($node | has($kw)) and (($p + [$kw]) | is_name | not))
                    | $node[$kw] | objects | .[]; . == false)
                or any(("additionalProperties", "unevaluatedProperties") as $kw
                    | select(($p + [$kw]) | is_name | not) | $node[$kw] | objects; has("not"))
              then .[$k].oth = true else . end)
            | (if ($node | has("properties")) and (($p + ["properties"]) | is_name | not) then
                .[$k].pfalse += [$node.properties | objects | to_entries[] | select(.value | never_valid) | .key]
              else . end)
          else . end);

  # True when a block keeps a key limit besides propertyNames.
  def other_limit: (.apf // false) or (.uef // false) or (.mp0 // false) or (.oth // false) or ((.pfalse // []) | length > 0);

  # True when a key name may match one of the patterns. A pattern jq cannot compile counts as a match,
  # so the caller falls back to the neutral line.
  def may_match($pats): . as $x | any($pats[]; . as $re | try ($x | test($re)) catch true);

  # True when the lines of two readable propertyNames rules (or a new rule, against an empty old one)
  # can be printed: an added pattern only when no other key limit of the block may reject the keys it
  # accepts, no removed name matches a new pattern (the key is still accepted), no added name matches
  # an old pattern (the key was already accepted), and every added name passes the other key limits of
  # the new block (an unconditional additionalProperties false that declares it, and nothing else).
  def names_ok($ob; $nb; $r):
    ($nb.names - $ob.names) as $add | ($ob.names - $nb.names) as $gone
    | ((($nb.patterns - $ob.patterns) | length) == 0 or ($r | other_limit | not))
    and all($gone[]; may_match($nb.patterns) | not)
      and all($add[]; may_match($ob.patterns) | not)
      and (($add | length) == 0
        or (((($r.apc // false) or ($r.uef // false) or ($r.mp0 // false) or ($r.oth // false)) | not)
          and all($add[]; . as $x | ($r.pfalse // []) | any(. == $x) | not)
          and all(($r.apsets // [])[]; . as $set | all($add[]; . as $x | $set | any(. == $x)))));

  # Every values path that has a schema node (a block the schema describes).
  def vnodes: (if type == "object" or . == true then [""] else [] end) + [paths(objects) | select(in_data | not) | vpath | select(visible)] | unique;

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
    | reduce ([objpaths[] | select((under_property_names | not) and (in_data | not))][]) as $p ({};
        ($root | getpath($p)) as $node
        | if ($node | has("const")) or (($node.enum? // null) | type) == "array" then
            ($p | vpath) as $k
            | if ($k | visible) then .[$k] = true else . end
          else . end);

  # { "<values path>": {ref, arr} } over every schema node of that values path (also anyOf/oneOf/allOf
  # members): ref when one holds a $ref, arr when one is an array (type array or items).
  def traits:
    . as $root
    | reduce ([objpaths[] | select((under_property_names | not) and (in_data | not))][]) as $p ({};
        ($root | getpath($p)) as $node
        | ($p | vpath) as $k
        | if ($k | visible) then
            .[$k] = ((.[$k] // {ref: false, arr: false})
              | .ref = (.ref or ($node | has("$ref")))
              | .arr = (.arr or ($node | has("items")) or ($node | has("prefixItems")) or ($node.type? == "array") or ((($node.type? | type) == "array") and ($node.type | any(. == "array")))))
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
      # A lone `propertyNames: false` accepted no key, so a readable new rule has nothing to be misread
      # against: it reads as a rule introduced.
      | ($oa | with_entries(select(.key as $k | (.value.nodes == [false] and $na[$k] != null and ($na[$k] | unreadable | not)) | not))) as $oe
      # A name a propertyNames line already reports is not repeated as a declared key: only where the
      # printed line names the keys (both sides readable, or the old side absent), not under a $ref.
      | [$keys[] as $k | select(($k | under_ref($refs) | not) and $na[$k] != null and ($na[$k] | unreadable | not) and ($oe[$k] == null or ($oe[$k] | unreadable | not)) and names_ok($oe[$k] // {names: [], patterns: []}; $na[$k]; $nkr[$k] // {})) | (($na[$k].names) - ($oe[$k].names // []))[] | (if $k == "" then "" else "\($k)." end) + .] as $acc_new
      | [$keys[] as $k | select(($k | under_ref($refs) | not) and $na[$k] != null and ($na[$k] | unreadable | not) and $oe[$k] != null and ($oe[$k] | unreadable | not) and names_ok($oe[$k]; $na[$k]; $nkr[$k] // {})) | (($oe[$k].names) - ($na[$k].names))[] | (if $k == "" then "" else "\($k)." end) + .] as $acc_gone
      | ( $keys[] as $key
          | $oe[$key] as $ob | $na[$key] as $nb | ($key | shown) as $k
          | "- `\($k)` changed the rule for which key names it accepts (see the raw diff)" as $neutral
          | if ($key | under_ref($refs)) then
              (if $ob != $nb then $neutral else empty end)
            elif $nb == null then
              (if any($nn[]; . == $key) then
                 (if ($nkr[$key].pnames // false) or ($nkr[$key] // {} | other_limit) then $neutral
                  else "- `\($k)` no longer restricts which keys it accepts" end)
               else empty end)
            elif $ob != null and ($ob | unreadable) then
              (if $ob.nodes != $nb.nodes then $neutral else empty end)
            elif $ob == null then
              if ($nb | unreadable) or (names_ok({names: [], patterns: []}; $nb; $nkr[$key] // {}) | not) then
                $neutral
              elif ($nb.names | length) == 0 then
                "- `\($k)` now accepts only keys matching: \($nb.patterns | fmt); any other key fails validation"
              else
                "- `\($k)` now accepts only the keys its schema lists: \($nb.names | fmt)\(if ($nb.patterns | length) > 0 then ", plus keys matching \($nb.patterns | fmt)" else "" end); any other key fails validation"
              end
            elif ($nb | unreadable) then $neutral
            elif names_ok($ob; $nb; $nkr[$key] // {}) | not then $neutral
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
               (if ($nkr[$key].pnames // false) or ($nkr[$key].apc // false) or ($nkr[$key].uef // false) or ($nkr[$key].mp0 // false) or ($nkr[$key].oth // false) then "- `\($k)` changed the rule for which key names it accepts (see the raw diff)"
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
