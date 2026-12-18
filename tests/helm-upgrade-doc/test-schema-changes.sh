#!/usr/bin/env bash
# shellcheck disable=SC2016  # fixture text with literal backticks, nothing to expand
# Runs src/docs/helm-upgrade-doc/scripts/schema-changes.sh against fixture schemas and
# compares its output line for line. Requires bash and jq.
set -euo pipefail

SCRIPT="${SCRIPT:-$(cd -- "$(dirname -- "$0")/../.." && pwd)/src/docs/helm-upgrade-doc/scripts/schema-changes.sh}"
[[ -f ${SCRIPT} ]] || { echo "not ok - schema-changes.sh not found at ${SCRIPT}" >&2; exit 1; }

WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT

fail=0
n=0
write() { # <name> <json>
  printf '%s\n' "$2" > "${WORK}/$1.json"
}
check() { # <label> <old name> <new name> <expected output>
  n=$((n + 1))
  local got rc=0
  got=$(bash "${SCRIPT}" "${WORK}/$2.json" "${WORK}/$3.json") || rc=$?
  if [[ ${rc} -eq 0 && ${got} == "$4" ]]; then
    echo "ok ${n} - $1"
  else
    echo "not ok ${n} - $1 (rc=${rc})"
    echo "  expected: $4"
    echo "  got:      ${got}"
    fail=1
  fi
}

# propertyNames enum: names added and removed.
write enum2 '{"properties":{"app":{"type":"object","properties":{"cfg":{"type":"object","propertyNames":{"enum":["A","B"]}}}}}}'
write enum4 '{"properties":{"app":{"type":"object","properties":{"cfg":{"type":"object","propertyNames":{"enum":["A","B","C","D"]}}}}}}'
check "enum names added, schema order kept" enum2 enum4 '- `app.cfg` now accepts: `C`, `D`'
check "enum names removed" enum4 enum2 '- `app.cfg` no longer accepts: `C`, `D` (values that still set them fail validation)'

# propertyNames anyOf with an enum and a pattern.
write anyof1 '{"properties":{"app":{"properties":{"cfg":{"propertyNames":{"anyOf":[{"enum":["A"]},{"pattern":"^X_"}]}}}}}}'
write anyof2 '{"properties":{"app":{"properties":{"cfg":{"propertyNames":{"anyOf":[{"enum":["A","B"]},{"pattern":"^Y_"}]}}}}}}'
check "anyOf enum name and pattern changed" anyof1 anyof2 '- `app.cfg` now accepts: `B`
- `app.cfg` now accepts keys matching: `^Y_`
- `app.cfg` no longer accepts keys matching: `^X_`'

# A restriction introduced or lifted.
write open '{"properties":{"app":{"properties":{"cfg":{"type":"object"}}}}}'
check "restriction introduced" open enum2 '- `app.cfg` now accepts only the keys its schema lists: `A`, `B`; any other key fails validation'
write openapp '{"properties":{"app":{"type":"object","properties":{"cfg":{"type":"object"}}}}}'
check "restriction lifted" enum2 openapp '- `app.cfg` no longer restricts which keys it accepts'

# Declared keys: only the outermost new path, and removal.
write decl1 '{"properties":{"a":{"type":"object"}}}'
write decl2 '{"properties":{"a":{"type":"object"},"blk":{"type":"object","properties":{"x":{},"y":{"properties":{"z":{}}}}}}}'
check "new declared block reported once" decl1 decl2 '- Keys the schema now declares: `blk`'
check "declared block removed" decl2 decl1 '- Keys the schema no longer declares: `blk`'

# A key that is both a new propertyNames name and a new declared key is reported once.
write sis1 '{"properties":{"app":{"properties":{"cfg":{"propertyNames":{"enum":["A"]},"properties":{"A":{}}}}}}}'
write sis2 '{"properties":{"app":{"properties":{"cfg":{"propertyNames":{"enum":["A","Z"]},"properties":{"A":{},"Z":{}}}}}}}'
check "declared key not repeated after propertyNames name" sis1 sis2 '- `app.cfg` now accepts: `Z`'

# A value enum.
write mode1 '{"properties":{"mode":{"enum":["a","b"]}}}'
write mode2 '{"properties":{"mode":{"enum":["b","c"]}}}'
check "value enum changed" mode1 mode2 '- `mode` now allows: `"c"`
- `mode` no longer allows: `"a"` (values that still use them fail validation)'

# An enum rewritten as const or as anyOf/oneOf alternatives is not "no longer restricts".
neutral_vals='- `mode` changed which values it accepts (see the raw diff)'
write mode_const '{"properties":{"mode":{"const":"a"}}}'
write mode_one '{"properties":{"mode":{"enum":["a"]}}}'
write mode_any '{"properties":{"mode":{"anyOf":[{"enum":["a"]},{"enum":["b"]}]}}}'
write mode_oneof_const '{"properties":{"mode":{"oneOf":[{"const":"a"},{"const":"b"}]}}}'
write mode_allof '{"properties":{"mode":{"allOf":[{"enum":["a","b"]}]}}}'
write mode_free '{"properties":{"mode":{"type":"string"}}}'
check "enum rewritten as const" mode_one mode_const "${neutral_vals}"
check "enum rewritten as anyOf of enums" mode1 mode_any "${neutral_vals}"
check "enum rewritten as oneOf of consts" mode1 mode_oneof_const "${neutral_vals}"
check "enum moved into allOf is the same rule" mode1 mode_allof ''
check "enum really removed still reads as lifted" mode1 mode_free '- `mode` no longer restricts its values to a fixed list'
check "const to enum is neutral, not a narrowing" mode_const mode1 "${neutral_vals}"
check "anyOf enums to enum is neutral" mode_any mode1 "${neutral_vals}"
check "free value to enum still reads as narrowing" mode_free mode1 '- `mode` now allows only: `"a"`, `"b"`; any other value fails validation'
write mode_empty '{"properties":{"mode":{"enum":[]}}}'
check "empty enum added is neutral" mode_free mode_empty "${neutral_vals}"

# An enum moved behind a $ref (also allOf: [{$ref}]) or into items is not a restriction lifted or added.
write ref_enum '{"properties":{"mode":{"type":"string","enum":["a","b"]}},"$defs":{"m":{"enum":["a","b"]}}}'
write ref_ref '{"properties":{"mode":{"$ref":"#/$defs/m"}},"$defs":{"m":{"enum":["a","b"]}}}'
write ref_allof '{"properties":{"mode":{"allOf":[{"$ref":"#/$defs/m"}]}},"$defs":{"m":{"enum":["a","b"]}}}'
write ref_free '{"properties":{"mode":{"type":"string"}},"$defs":{"m":{"enum":["a","b"]}}}'
check "enum moved behind a \$ref is neutral" ref_enum ref_ref "${neutral_vals}"
check "enum moved out of a \$ref is neutral" ref_ref ref_enum "${neutral_vals}"
check "enum moved behind allOf \$ref is neutral" ref_enum ref_allof "${neutral_vals}"
check "enum moved out of allOf \$ref is neutral" ref_allof ref_enum "${neutral_vals}"
check "free value to \$ref is not called a narrowing" ref_free ref_ref ''
write items_enum '{"properties":{"mode":{"type":"array","items":{"type":"string","enum":["a","b"]}}}}'
write items_scalar '{"properties":{"mode":{"type":"string","enum":["a","b"]}}}'
write items_free '{"properties":{"mode":{"type":"array","items":{"type":"string"}}}}'
check "enum moved into items is neutral" items_scalar items_enum "${neutral_vals}"
check "enum moved out of items is neutral" items_enum items_scalar "${neutral_vals}"
check "enum added to items of an array that stays reads as before" items_free items_enum '- `mode[]` now allows only: `"a"`, `"b"`; any other value fails validation'

# Required keys.
write req1 '{"properties":{"app":{"required":["x"],"properties":{"x":{},"y":{}}}}}'
write req2 '{"properties":{"app":{"required":["x","y"],"properties":{"x":{},"y":{}}}}}'
check "key added to required" req1 req2 '- `app` now requires: `y` (a release fails validation unless the chart values.yaml or the release values set them; a release value of null removes the chart default)'
check "key removed from required is not reported" req2 req1 ''
write reqroot '{"required":["app"],"properties":{"app":{"properties":{"x":{}}}}}'
write reqroot0 '{"properties":{"app":{"properties":{"x":{}}}}}'
check "root required added" reqroot0 reqroot '- `(root)` now requires: `app` (a release fails validation unless the chart values.yaml or the release values set them; a release value of null removes the chart default)'
write reqnew '{"properties":{"other":{},"app":{"required":["x"],"properties":{"x":{}}}}}'
write reqnew0 '{"properties":{"other":{}}}'
check "required inside a new block is reported with the block only" reqnew0 reqnew '- Keys the schema now declares: `app`'

# Conditional or negated keywords are not unconditional rules: nothing is reported.
write cond0 '{"properties":{"db":{"allOf":[{"if":{"required":["a"]},"then":{"required":["a"]}}],"anyOf":[{"required":["a"]}],"oneOf":[{"required":["a"]},{"required":["a"]}],"not":{"required":["a"]}}}}'
write cond_if '{"properties":{"db":{"allOf":[{"if":{"required":["a","mode"]},"then":{"required":["a"]}}],"anyOf":[{"required":["a"]}],"oneOf":[{"required":["a"]},{"required":["a"]}],"not":{"required":["a"]}}}}'
write cond_then '{"properties":{"db":{"allOf":[{"if":{"required":["a"]},"then":{"required":["a","b"]}}],"anyOf":[{"required":["a"]}],"oneOf":[{"required":["a"]},{"required":["a"]}],"not":{"required":["a"]}}}}'
write cond_not '{"properties":{"db":{"allOf":[{"if":{"required":["a"]},"then":{"required":["a"]}}],"anyOf":[{"required":["a"]}],"oneOf":[{"required":["a"]},{"required":["a"]}],"not":{"required":["a","b"]}}}}'
write cond_oneof '{"properties":{"db":{"allOf":[{"if":{"required":["a"]},"then":{"required":["a"]}}],"anyOf":[{"required":["a"]}],"oneOf":[{"required":["a"]},{"required":["a","b"]}],"not":{"required":["a"]}}}}'
write cond_anyof '{"properties":{"db":{"allOf":[{"if":{"required":["a"]},"then":{"required":["a"]}}],"anyOf":[{"required":["a","b"]}],"oneOf":[{"required":["a"]},{"required":["a"]}],"not":{"required":["a"]}}}}'
check "required added in if is not reported" cond0 cond_if ''
check "required added in then is not reported" cond0 cond_then ''
check "required added in not is not reported" cond0 cond_not ''
check "required added in oneOf is not reported" cond0 cond_oneof ''
check "required added in anyOf is not reported" cond0 cond_anyof ''
write condenum0 '{"properties":{"db":{"not":{"enum":["x"]},"anyOf":[{"enum":["x"]}]}}}'
write condenum1 '{"properties":{"db":{"not":{"enum":["x","y"]},"anyOf":[{"enum":["x","y"]}]}}}'
check "value enum under not/anyOf is not reported" condenum0 condenum1 ''
write condpn0 '{"properties":{"db":{"not":{"propertyNames":{"enum":["x"]}}}}}'
write condpn1 '{"properties":{"db":{"not":{"propertyNames":{"enum":["x","y"]}}}}}'
check "propertyNames under not is not read as an allow-list" condpn0 condpn1 ''
write allof0 '{"properties":{"db":{"allOf":[{"required":["a"]}]}}}'
write allof1 '{"properties":{"db":{"allOf":[{"required":["a","b"]}]}}}'
check "required added under allOf is still reported" allof0 allof1 '- `db` now requires: `b` (a release fails validation unless the chart values.yaml or the release values set them; a release value of null removes the chart default)'

# definitions/$defs are not values paths.
write defs1 '{"properties":{"a":{}},"$defs":{"t":{"enum":["x"]}}}'
write defs2 '{"properties":{"a":{}},"$defs":{"t":{"enum":["x","y"]},"u":{"properties":{"k":{}}}}}'
check "definitions ignored" defs1 defs2 ''
write defsr1 '{"properties":{"a":{}},"$defs":{"t":{"required":["x"]}}}'
write defsr2 '{"properties":{"a":{}},"$defs":{"t":{"required":["x","y"]}}}'
check "required under \$defs is not a values path" defsr1 defsr2 ''

# The schema file added or removed (empty or missing file stands for no schema).
: > "${WORK}/none.json"
check "schema file added" none enum2 '- The chart now ships a values.schema.json file: Helm validates release values against it on install and upgrade'
check "schema file removed" enum2 absent '- The chart no longer ships a values.schema.json file: Helm stops validating release values'
check "no schema on either side" none absent ''
check "identical schemas" enum4 enum4 ''

# A list over the cap ends with "and N more".
jq -n '{properties:{app:{properties:{cfg:{propertyNames:{enum:["K0"]}}}}}}' > "${WORK}/cap0.json"
jq -n '{properties:{app:{properties:{cfg:{propertyNames:{enum:[range(45) | "K\(.)"]}}}}}}' > "${WORK}/cap45.json"
expected="- \`app.cfg\` now accepts: $(for i in $(seq 1 40); do printf '`K%s`, ' "$i"; done)and 4 more"
check "list capped at 40" cap0 cap45 "${expected}"

# Valid JSON never makes the script fail: an old node that cannot take the key reads as absent.
write bool0 '{"additionalProperties":false}'
write bool1 '{"additionalProperties":{"properties":{"y":{"required":["z"],"properties":{"z":{}}}}}}'
check "additionalProperties false -> schema with a nested required" bool0 bool1 '- `(root)` now accepts keys its schema does not declare
- Keys the schema now declares: `<any>.y`'
write true0 '{"properties":{"x":true}}'
write true1 '{"properties":{"x":{"properties":{"y":{"required":["z"],"properties":{"z":{}}}}}}}'
check "property true -> object with a nested required" true0 true1 '- Keys the schema now declares: `x`'
write tuple0 '{"properties":{"l":{"items":[{"type":"string"}]}}}'
write tuple1 '{"properties":{"l":{"items":{"properties":{"b":{"required":["x"],"properties":{"x":{}}}}}}}}'
check "tuple items -> items schema with a nested required" tuple0 tuple1 '- Keys the schema now declares: `l[].b`'
write str0 '{"properties":{"x":"s"}}'
write str1 '{"properties":{"x":{"required":["a"]}}}'
check "property string -> object with required" str0 str1 '- Keys the schema now declares: `x`'

# propertyNames forms with no readable names or patterns: never "accepts only the keys its schema lists".
write names_none '{"properties":{"a":{"type":"object"}}}'
write names_not '{"properties":{"a":{"propertyNames":{"not":{"enum":["x"]}}}}}'
write names_max '{"properties":{"a":{"propertyNames":{"maxLength":5}}}}'
write names_max9 '{"properties":{"a":{"propertyNames":{"maxLength":9}}}}'
write names_ref '{"properties":{"a":{"propertyNames":{"$ref":"#/$defs/k"}}},"$defs":{"k":{"enum":["x"]}}}'
neutral='- `a` changed the rule for which key names it accepts (see the raw diff)'
check "propertyNames not.enum added" names_none names_not "${neutral}"
check "propertyNames maxLength added" names_none names_max "${neutral}"
check "propertyNames maxLength changed" names_max names_max9 "${neutral}"
check "propertyNames \$ref added" names_none names_ref "${neutral}"
check "propertyNames maxLength unchanged" names_max names_max ''
write names_pat '{"properties":{"a":{"propertyNames":{"pattern":"^X_"}}}}'
check "propertyNames pattern only introduced" names_none names_pat '- `a` now accepts only keys matching: `^X_`; any other key fails validation'

# A block removed together with its propertyNames: the removed key says it, no "no longer restricts".
write gone_old '{"properties":{"app":{"properties":{"cfg":{"propertyNames":{"enum":["A"]}}}}}}'
write gone_new '{"properties":{"app":{"type":"object"}}}'
check "block with propertyNames removed is reported once" gone_old gone_new '- Keys the schema no longer declares: `app.cfg`'
write gone_root0 '{"propertyNames":{"enum":["a"]}}'
write gone_root1 '{"type":"object"}'
check "root propertyNames lifted while the root stays" gone_root0 gone_root1 '- `(root)` no longer restricts which keys it accepts'

# Values under default, examples, const and enum are data, not schema.
write data0 '{"properties":{"a":{"default":{"required":["x"]},"examples":[{"enum":["q"]}],"const":{"required":["c"]},"enum":[{"required":["e"]}]}}}'
write data1 '{"properties":{"a":{"default":{"required":["x","y"],"properties":{"z":{}}},"examples":[{"enum":["q","r"]}],"const":{"required":["c","d"]},"enum":[{"required":["e","f"]}]}}}'
check "default, examples, const and enum hold data" data0 data1 '- `a` now allows: `{"required":["e","f"]}`
- `a` no longer allows: `{"required":["e"]}` (values that still use them fail validation)'
write dprop0 '{"properties":{"default":{"required":["x"]},"examples":{"enum":["p"]}}}'
write dprop1 '{"properties":{"default":{"required":["x","y"]},"examples":{"enum":["p","q"]}}}'
check "a property named default or examples is still schema" dprop0 dprop1 '- `default` now requires: `y` (a release fails validation unless the chart values.yaml or the release values set them; a release value of null removes the chart default)
- `examples` now allows: `"q"`'

# A root-level propertyNames name is reported once.
write root1 '{"propertyNames":{"enum":["a"]},"properties":{"a":{}}}'
write root2 '{"propertyNames":{"enum":["a","b"]},"properties":{"a":{},"b":{}}}'
check "root propertyNames name reported once" root1 root2 '- `(root)` now accepts: `b`'
check "root propertyNames name removed reported once" root2 root1 '- `(root)` no longer accepts: `b` (values that still set them fail validation)'

# additionalProperties false on a block both schemas have.
write ap0 '{"properties":{"o":{"type":"object","properties":{"a":{}}}}}'
write ap1 '{"properties":{"o":{"type":"object","properties":{"a":{}},"additionalProperties":false}}}'
write ap2 '{"properties":{"o":{"type":"object","properties":{"a":{}},"additionalProperties":true}}}'
check "additionalProperties absent -> false" ap0 ap1 '- `o` now rejects keys its schema does not declare'
check "additionalProperties false -> absent" ap1 ap0 '- `o` now accepts keys its schema does not declare'
check "additionalProperties false -> true" ap1 ap2 '- `o` now accepts keys its schema does not declare'
check "additionalProperties true -> false" ap2 ap1 '- `o` now rejects keys its schema does not declare'
write ap_new '{"properties":{"o":{"type":"object","properties":{"a":{}}},"p":{"additionalProperties":false}}}'
check "additionalProperties false on a new block is not repeated" ap0 ap_new '- Keys the schema now declares: `p`'
write ap_kw '{"properties":{"additionalProperties":true}}'
write ap_kw1 '{"properties":{"additionalProperties":false}}'
check "a property named additionalProperties is not the keyword" ap_kw ap_kw1 ''

# An enum added to a key the old schema already had.
write en0 '{"properties":{"m":{"type":"string"},"k":{"type":"string"}}}'
write en1 '{"properties":{"m":{"type":"string","enum":["a","b"]},"k":{"type":"string"}}}'
check "enum added to an existing key narrows it" en0 en1 '- `m` now allows only: `"a"`, `"b"`; any other value fails validation'
check "enum removed from a key that stays" en1 en0 '- `m` no longer restricts its values to a fixed list'
write en_gone '{"properties":{"k":{"type":"string"}}}'
check "enum removed with its key is left to the declared-keys line" en1 en_gone '- Keys the schema no longer declares: `m`'
write en_wide '{"properties":{"m":{"type":"string","enum":["a","b","c"]},"k":{"type":"string"}}}'
check "value added to an existing enum widens it" en1 en_wide '- `m` now allows: `"c"`'
check "value removed from an existing enum narrows it" en_wide en1 '- `m` no longer allows: `"c"` (values that still use them fail validation)'
write en_new '{"properties":{"m":{"type":"string"},"k":{"type":"string"},"z":{"enum":["a"]}}}'
check "enum on a new key is not reported as allowed" en0 en_new '- Keys the schema now declares: `z`'

# A propertyNames enum introduced on a block: the names are listed, capped like every other list.
write many_names "$(jq -cn '{properties:{app:{type:"object",propertyNames:{enum:[range(45) | "K\(.)"]}}}}')"
write one_name '{"properties":{"app":{"type":"object"}}}'
check "introduced propertyNames lists the names, capped" one_name many_names "- \`app\` now accepts only the keys its schema lists: $(jq -rn '[range(40) | "`K\(.)`"] | join(", ")'), and 5 more; any other key fails validation"

# anyOf/oneOf members that are not objects (boolean, string, number, array) read as absent.
write mem0 '{"properties":{"a":{"type":"object"}}}'
write mem_bool '{"properties":{"a":{"propertyNames":{"anyOf":[true,{"enum":["x"]}]}}}}'
check "anyOf with a true member restricts nothing: neutral" mem0 mem_bool '- `a` changed the rule for which key names it accepts (see the raw diff)'
write mem_open_one '{"properties":{"a":{"propertyNames":{"oneOf":[{},{"pattern":"^X_"}]}}}}'
check "oneOf with an empty-schema member restricts nothing: neutral" mem0 mem_open_one '- `a` changed the rule for which key names it accepts (see the raw diff)'
write mem_open_gone '{"properties":{"a":{"propertyNames":{"anyOf":[true,{"enum":["x","y"]}]}}}}'
check "anyOf with a true member, names changed: neutral" mem_bool mem_open_gone '- `a` changed the rule for which key names it accepts (see the raw diff)'
write mem_mixed '{"properties":{"a":{"propertyNames":{"oneOf":["s",3,["enum"],null,{"pattern":"^X_"},{"enum":["k","l"]}]}}}}'
check "oneOf with string, number, array and null members" mem0 mem_mixed '- `a` now accepts only the keys its schema lists: `k`, `l`, plus keys matching `^X_`; any other key fails validation'
write mem_arr '{"properties":{"a":{"propertyNames":{"anyOf":[[{"enum":["z"]}],false,{"enum":["x"]}]}}}}'
write mem_arr2 '{"properties":{"a":{"propertyNames":{"anyOf":[[{"enum":["z"]}],false,{"enum":["x","y"]}]}}}}'
check "anyOf members that are an array and false are ignored" mem_arr mem_arr2 '- `a` now accepts: `y`'

# A property literally named "properties" still has its own propertyNames and additionalProperties keywords.
write pp0 '{"properties":{"properties":{"type":"object","propertyNames":{"enum":["a"]},"properties":{"a":{}}}}}'
write pp1 '{"properties":{"properties":{"type":"object","propertyNames":{"enum":["a","b"]},"properties":{"a":{}}}}}'
write pp2 '{"properties":{"properties":{"type":"object","propertyNames":{"enum":["a"]},"properties":{"a":{}},"additionalProperties":false}}}'
check "propertyNames on a property named properties" pp0 pp1 '- `properties` now accepts: `b`'
check "additionalProperties false on a property named properties" pp0 pp2 '- `properties` now rejects keys its schema does not declare'

# A propertyNames anyOf/oneOf member with no enum and no pattern ($ref, maxLength, type, not) can accept
# names the others do not list: the rule is unreadable, never "accepts only" or "no longer accepts".
nm_neutral='- `cm` changed the rule for which key names it accepts (see the raw diff)'
write nm_none '{"properties":{"cm":{"type":"object"}}}'
write nm_full '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A","B"]},{"pattern":"^(DS_)[A-Z0-9_]+$"}]}}}}'
write nm_patref '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A","B"]},{"$ref":"#/$defs/ds"}]}}},"$defs":{"ds":{"pattern":"^(DS_)[A-Z0-9_]+$"}}}'
write nm_enumref '{"properties":{"cm":{"propertyNames":{"anyOf":[{"$ref":"#/$defs/en"},{"pattern":"^(DS_)[A-Z0-9_]+$"}]}}},"$defs":{"en":{"enum":["A","B"]}}}'
write nm_maxlen '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["x"]},{"maxLength":5}]}}}}'
write nm_type '{"properties":{"cm":{"propertyNames":{"oneOf":[{"enum":["x"]},{"type":"string"}]}}}}'
check "propertyNames pattern member moved behind a \$ref: neutral" nm_full nm_patref "${nm_neutral}"
check "propertyNames enum member moved behind a \$ref: neutral" nm_full nm_enumref "${nm_neutral}"
check "propertyNames anyOf with a maxLength member introduced: neutral" nm_none nm_maxlen "${nm_neutral}"
check "propertyNames oneOf with a type member introduced: neutral" nm_none nm_type "${nm_neutral}"
check "propertyNames anyOf with a \$ref member introduced: neutral" nm_none nm_patref "${nm_neutral}"

# A $ref on the block itself, a parent or the root hides what the block holds behind a definition:
# no declared-key, additionalProperties, propertyNames, required or enum claim about it.
write ref_inline '{"properties":{"global":{"type":"object","properties":{"os":{"type":"object","additionalProperties":false,"required":["bucket"],"properties":{"bucket":{"type":"string"},"provider":{"enum":["s3","gcs"]}}}}}}}'
write ref_moved '{"properties":{"global":{"type":"object","properties":{"os":{"$ref":"#/definitions/os"}}}},"definitions":{"os":{"type":"object","additionalProperties":false,"required":["bucket"],"properties":{"bucket":{"type":"string"},"provider":{"enum":["s3","gcs"]}}}}}'
check "blocks moved behind a \$ref into definitions: no claim" ref_inline ref_moved ''
check "blocks inlined from a \$ref: no claim" ref_moved ref_inline ''
write root_plain '{"type":"object","additionalProperties":false,"properties":{"image":{"type":"string"},"replicas":{"type":"integer"}}}'
write root_ref '{"$ref":"#/definitions/Values","definitions":{"Values":{"type":"object","additionalProperties":false,"properties":{"image":{"type":"string"},"replicas":{"type":"integer"}}}}}'
check "whole schema wrapped in a root \$ref: no claim" root_plain root_ref ''
check "whole schema unwrapped from a root \$ref: no claim" root_ref root_plain ''
write par_enum '{"properties":{"app":{"type":"object","properties":{"mode":{"enum":["a","b"]}}}}}'
write par_allof '{"properties":{"app":{"allOf":[{"$ref":"#/definitions/app"}],"properties":{"mode":{"type":"string"}}}},"definitions":{"app":{"type":"object","properties":{"mode":{"enum":["a","b"]}}}}}'
check "enum moved behind a parent allOf \$ref: neutral" par_enum par_allof '- `app.mode` changed which values it accepts (see the raw diff)'
check "enum moved out of a parent allOf \$ref: neutral" par_allof par_enum '- `app.mode` changed which values it accepts (see the raw diff)'
write blk_nm '{"properties":{"cm":{"type":"object","propertyNames":{"enum":["A"]}}}}'
write blk_nm_ref '{"properties":{"cm":{"$ref":"#/definitions/cm"}},"definitions":{"cm":{"type":"object","propertyNames":{"enum":["A"]}}}}'
check "block with propertyNames moved behind a \$ref: neutral" blk_nm blk_nm_ref "${nm_neutral}"
write ref_other '{"properties":{"cm":{"type":"object"},"other":{"type":"object","properties":{"x":{"type":"string"}}},"svc":{"$ref":"#/definitions/svc"}},"definitions":{"svc":{"type":"object"}}}'
write ref_other2 '{"properties":{"cm":{"type":"object"},"other":{"type":"object","properties":{"x":{"type":"string"},"y":{"type":"string"}}},"svc":{"$ref":"#/definitions/svc"}},"definitions":{"svc":{"type":"object"}}}'
check "a \$ref elsewhere does not hide a declared key" ref_other ref_other2 '- Keys the schema now declares: `other.y`'

# Key rules that combine: a propertyNames line and an additionalProperties line never contradict each
# other. "no longer restricts" needs no propertyNames and no additionalProperties false in the new block;
# "now accepts keys its schema does not declare" needs no propertyNames in the new block.
kr_neutral='- `cm` changed the rule for which key names it accepts (see the raw diff)'
write kr_names_ap '{"properties":{"cm":{"type":"object","additionalProperties":false,"propertyNames":{"enum":["A"]}}}}'
write kr_ap_only '{"properties":{"cm":{"type":"object","additionalProperties":false}}}'
check "propertyNames removed while additionalProperties false stays: neutral" kr_names_ap kr_ap_only "${kr_neutral}"
write kr_enum '{"properties":{"cm":{"type":"object","propertyNames":{"enum":["A"]}}}}'
write kr_refactor '{"properties":{"cm":{"type":"object","additionalProperties":false,"properties":{"A":{}}}}}'
check "propertyNames enum refactored to additionalProperties false: neutral, never both lines" kr_enum kr_refactor "${kr_neutral}
- \`cm\` now rejects keys its schema does not declare
- Keys the schema now declares: \`cm.A\`"
write kr_ap_true '{"properties":{"cm":{"type":"object","additionalProperties":true,"propertyNames":{"enum":["A"]}}}}'
check "additionalProperties false -> true while propertyNames stays: neutral" kr_names_ap kr_ap_true "${kr_neutral}"
write kr_names_false '{"properties":{"cm":{"type":"object","propertyNames":false}}}'
check "propertyNames false is not read as lifted" kr_enum kr_names_false "${kr_neutral}"
write kr_plain '{"properties":{"cm":{"type":"object"}}}'
check "propertyNames lifted with nothing else still says so" kr_enum kr_plain '- `cm` no longer restricts which keys it accepts'
check "additionalProperties false lifted with no propertyNames still says so" kr_ap_only kr_plain '- `cm` now accepts keys its schema does not declare'
write kr_names_obj_empty '{"properties":{"cm":{"type":"object","propertyNames":{}}}}'
check "propertyNames replaced by an empty object: neutral" kr_enum kr_names_obj_empty "${kr_neutral}"

# A propertyNames node with a keyword besides enum, pattern, anyOf and oneOf, or a top-level enum or
# pattern next to anyOf/oneOf, is unreadable: only the neutral line when it changed.
write un_pat0 '{"properties":{"cm":{"propertyNames":{"pattern":"^A"}}}}'
write un_pat1 '{"properties":{"cm":{"propertyNames":{"pattern":"^[AB]","allOf":[{"pattern":"^A"}]}}}}'
check "propertyNames pattern gains an allOf: neutral" un_pat0 un_pat1 "${kr_neutral}"
write un_enum0 '{"properties":{"cm":{"propertyNames":{"enum":["A","B"]}}},"definitions":{"n":{"type":"string"}}}'
write un_enum1 '{"properties":{"cm":{"propertyNames":{"$ref":"#/definitions/n","enum":["A","B","C"]}}},"definitions":{"n":{"type":"string"}}}'
check "propertyNames enum gains a \$ref: neutral" un_enum0 un_enum1 "${kr_neutral}"
write un_mix0 '{"properties":{"cm":{"propertyNames":{"enum":["A","B"],"anyOf":[{"enum":["A","C"]},{"pattern":"^Z"}]}}}}'
write un_mix1 '{"properties":{"cm":{"propertyNames":{"enum":["A","B","D"],"anyOf":[{"enum":["A","C"]},{"pattern":"^Z"}]}}}}'
check "propertyNames enum next to anyOf changed: neutral" un_mix0 un_mix1 "${kr_neutral}"
write un_const '{"properties":{"cm":{"propertyNames":{"const":"A"}}}}'
check "propertyNames const introduced: neutral" kr_plain un_const "${kr_neutral}"
check "unreadable propertyNames to a readable enum: neutral" un_const kr_enum "${kr_neutral}"
check "unreadable propertyNames unchanged: nothing" un_mix0 un_mix0 ''

# Invalid JSON exits non-zero.
write bad '{not json'
n=$((n + 1))
if bash "${SCRIPT}" "${WORK}/bad.json" "${WORK}/enum2.json" > /dev/null 2>&1; then
  echo "not ok ${n} - invalid JSON must exit non-zero"
  fail=1
else
  echo "ok ${n} - invalid JSON exits non-zero"
fi

exit "${fail}"
