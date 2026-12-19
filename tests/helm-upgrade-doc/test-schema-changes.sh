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

# anyOf members that are not objects (string, number, array, null) or false read as absent; true is unreadable.
write mem0 '{"properties":{"a":{"type":"object"}}}'
write mem_bool '{"properties":{"a":{"propertyNames":{"anyOf":[true,{"enum":["x"]}]}}}}'
check "anyOf with a true member restricts nothing: neutral" mem0 mem_bool '- `a` changed the rule for which key names it accepts (see the raw diff)'
write mem_open_one '{"properties":{"a":{"propertyNames":{"anyOf":[{},{"pattern":"^X_"}]}}}}'
check "anyOf with an empty-schema member restricts nothing: neutral" mem0 mem_open_one '- `a` changed the rule for which key names it accepts (see the raw diff)'
write mem_open_gone '{"properties":{"a":{"propertyNames":{"anyOf":[true,{"enum":["x","y"]}]}}}}'
check "anyOf with a true member, names changed: neutral" mem_bool mem_open_gone '- `a` changed the rule for which key names it accepts (see the raw diff)'
write mem_mixed '{"properties":{"a":{"propertyNames":{"anyOf":["s",3,["enum"],null,{"pattern":"^X_"},{"enum":["k","l"]}]}}}}'
check "anyOf with string, number, array and null members" mem0 mem_mixed '- `a` now accepts only the keys its schema lists: `k`, `l`, plus keys matching `^X_`; any other key fails validation'
write mem_arr '{"properties":{"a":{"propertyNames":{"anyOf":[[{"enum":["z"]}],false,{"enum":["x"]}]}}}}'
write mem_arr2 '{"properties":{"a":{"propertyNames":{"anyOf":[[{"enum":["z"]}],false,{"enum":["x","y"]}]}}}}'
check "anyOf members that are an array and false are ignored" mem_arr mem_arr2 '- `a` now accepts: `y`'

# A property literally named "properties" still has its own propertyNames and additionalProperties keywords.
write pp0 '{"properties":{"properties":{"type":"object","propertyNames":{"enum":["a"]},"properties":{"a":{}}}}}'
write pp1 '{"properties":{"properties":{"type":"object","propertyNames":{"enum":["a","b"]},"properties":{"a":{}}}}}'
write pp2 '{"properties":{"properties":{"type":"object","propertyNames":{"enum":["a"]},"properties":{"a":{}},"additionalProperties":false}}}'
check "propertyNames on a property named properties" pp0 pp1 '- `properties` now accepts: `b`'
check "additionalProperties false on a property named properties" pp0 pp2 '- `properties` now rejects keys its schema does not declare'

# A propertyNames anyOf member with no enum and no pattern ($ref, maxLength, type, not) can accept
# names the others do not list: the rule is unreadable, never "accepts only" or "no longer accepts".
nm_neutral='- `cm` changed the rule for which key names it accepts (see the raw diff)'
write nm_none '{"properties":{"cm":{"type":"object"}}}'
write nm_full '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A","B"]},{"pattern":"^(DS_)[A-Z0-9_]+$"}]}}}}'
write nm_patref '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A","B"]},{"$ref":"#/$defs/ds"}]}}},"$defs":{"ds":{"pattern":"^(DS_)[A-Z0-9_]+$"}}}'
write nm_enumref '{"properties":{"cm":{"propertyNames":{"anyOf":[{"$ref":"#/$defs/en"},{"pattern":"^(DS_)[A-Z0-9_]+$"}]}}},"$defs":{"en":{"enum":["A","B"]}}}'
write nm_maxlen '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["x"]},{"maxLength":5}]}}}}'
write nm_type '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["x"]},{"type":"string"}]}}}}'
check "propertyNames pattern member moved behind a \$ref: neutral" nm_full nm_patref "${nm_neutral}"
check "propertyNames enum member moved behind a \$ref: neutral" nm_full nm_enumref "${nm_neutral}"
check "propertyNames anyOf with a maxLength member introduced: neutral" nm_none nm_maxlen "${nm_neutral}"
check "propertyNames anyOf with a type member introduced: neutral" nm_none nm_type "${nm_neutral}"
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
# other. "no longer restricts" needs none of propertyNames, additionalProperties false (any position),
# unevaluatedProperties false and maxProperties 0 in the new block; "now accepts keys its schema does
# not declare" needs none of propertyNames, additionalProperties false under a conditional,
# unevaluatedProperties false and maxProperties 0.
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

# A propertyNames node with a keyword besides enum, pattern and anyOf, or a top-level enum or
# pattern next to anyOf, is unreadable: only the neutral line when it changed.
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

# Root key rules: the root block follows the same rules as a nested block.
write rk_enum '{"propertyNames":{"enum":["a","b"]},"properties":{"a":{},"b":{}}}'
write rk_ap '{"additionalProperties":false,"properties":{"a":{},"b":{}}}'
write rk_false '{"propertyNames":false,"properties":{"a":{},"b":{}}}'
rk_neutral='- `(root)` changed the rule for which key names it accepts (see the raw diff)'
check "root propertyNames enum -> root additionalProperties false: neutral next to rejects" rk_enum rk_ap "${rk_neutral}
- \`(root)\` now rejects keys its schema does not declare"
check "root propertyNames enum -> root propertyNames false: neutral" rk_enum rk_false "${rk_neutral}"
check "root additionalProperties false -> root propertyNames enum: accepts only, then neutral" rk_ap rk_enum '- `(root)` now accepts only the keys its schema lists: `a`, `b`; any other key fails validation
- `(root)` changed the rule for which key names it accepts (see the raw diff)'

# Another key limit in the new block keeps the neutral line: additionalProperties false under a
# conditional, unevaluatedProperties false, maxProperties 0.
ko_neutral='- `o` changed the rule for which key names it accepts (see the raw diff)'
write ko_ap '{"properties":{"o":{"type":"object","properties":{"a":{}},"additionalProperties":false}}}'
write ko_if '{"properties":{"o":{"type":"object","properties":{"a":{}},"if":{"required":["a"]},"then":{"additionalProperties":false}}}}'
write ko_else '{"properties":{"o":{"type":"object","properties":{"a":{}},"if":{"required":["a"]},"else":{"additionalProperties":false}}}}'
write ko_not '{"properties":{"o":{"type":"object","properties":{"a":{}},"not":{"additionalProperties":false}}}}'
write ko_anyof '{"properties":{"o":{"type":"object","properties":{"a":{}},"anyOf":[{"additionalProperties":false}]}}}'
write ko_oneof '{"properties":{"o":{"type":"object","properties":{"a":{}},"oneOf":[{"additionalProperties":false}]}}}'
check "additionalProperties false moved under then: neutral" ko_ap ko_if "${ko_neutral}"
check "additionalProperties false moved under else: neutral" ko_ap ko_else "${ko_neutral}"
check "additionalProperties false moved under not: neutral" ko_ap ko_not "${ko_neutral}"
check "additionalProperties false moved under anyOf: neutral" ko_ap ko_anyof "${ko_neutral}"
check "additionalProperties false moved under oneOf: neutral" ko_ap ko_oneof "${ko_neutral}"
write ko_uef '{"properties":{"o":{"type":"object","properties":{"a":{}},"unevaluatedProperties":false}}}'
write ko_max0 '{"properties":{"o":{"type":"object","properties":{"a":{}},"maxProperties":0}}}'
write ko_max1 '{"properties":{"o":{"type":"object","properties":{"a":{}},"maxProperties":1}}}'
write ko_uef_schema '{"properties":{"o":{"type":"object","properties":{"a":{}},"unevaluatedProperties":{"type":"string"}}}}'
write ko_enum '{"properties":{"o":{"type":"object","propertyNames":{"enum":["a"]},"properties":{"a":{}}}}}'
check "additionalProperties false -> unevaluatedProperties false: neutral" ko_ap ko_uef "${ko_neutral}"
check "propertyNames enum -> unevaluatedProperties false: neutral" ko_enum ko_uef "${ko_neutral}"
check "propertyNames enum -> maxProperties 0: neutral" ko_enum ko_max0 "${ko_neutral}"
check "additionalProperties false -> maxProperties 0: neutral" ko_ap ko_max0 "${ko_neutral}"
check "additionalProperties false -> maxProperties 1 still says accepts" ko_ap ko_max1 '- `o` now accepts keys its schema does not declare'
check "additionalProperties false -> unevaluatedProperties schema still says accepts" ko_ap ko_uef_schema '- `o` now accepts keys its schema does not declare'
check "propertyNames enum -> maxProperties 1 still says no longer restricts" ko_enum ko_max1 '- `o` no longer restricts which keys it accepts'
check "propertyNames enum -> unevaluatedProperties schema still says no longer restricts" ko_enum ko_uef_schema '- `o` no longer restricts which keys it accepts'
write ko_apf_only '{"properties":{"o":{"type":"object","properties":{"a":{}},"additionalProperties":false,"maxProperties":0}}}'
check "unconditional additionalProperties false next to maxProperties 0 -> maxProperties 0 only: neutral" ko_apf_only ko_max0 "${ko_neutral}"

# propertyNames is read only when it is plainly one enum, one pattern or an anyOf of those: JSON Schema
# applies every keyword and every allOf member together.
write pnames_plain '{"properties":{"cm":{"type":"object"}}}'
write pnames_ep0 '{"properties":{"cm":{"propertyNames":{"enum":["ZED"],"pattern":"^Z"}}}}'
write pnames_ep1 '{"properties":{"cm":{"propertyNames":{"enum":["ZED","A"],"pattern":"^Z"}}}}'
check "propertyNames enum with pattern, enum widened: neutral, never accepts A" pnames_ep0 pnames_ep1 "${kr_neutral}"
check "propertyNames enum with pattern introduced: neutral" pnames_plain pnames_ep0 "${kr_neutral}"
write pnames_any_not '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A","B"],"not":{"const":"B"}}]}}}}'
write pnames_any_type '{"properties":{"cm":{"propertyNames":{"anyOf":[{"type":"string","enum":["A"]}]}}}}'
write pnames_any_both '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A"],"pattern":"^A"}]}}}}'
write pnames_any_empty '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A"]},{}]}}}}'
write pnames_any_ok '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A","B"]}]}}}}'
check "anyOf member with enum and not introduced: neutral" pnames_plain pnames_any_not "${kr_neutral}"
check "anyOf member with type and enum introduced: neutral" pnames_plain pnames_any_type "${kr_neutral}"
check "anyOf member with enum and pattern introduced: neutral" pnames_plain pnames_any_both "${kr_neutral}"
check "anyOf with an empty member introduced: neutral" pnames_plain pnames_any_empty "${kr_neutral}"
check "anyOf enum member gains a not: neutral" pnames_any_ok pnames_any_not "${kr_neutral}"
write pnames_one0 '{"properties":{"cm":{"propertyNames":{"oneOf":[{"enum":["A"]},{"enum":["B"]}]}}}}'
write pnames_one1 '{"properties":{"cm":{"propertyNames":{"oneOf":[{"enum":["A"]},{"enum":["C"]}]}}}}'
check "oneOf introduced: neutral" pnames_plain pnames_one0 "${kr_neutral}"
check "oneOf changed: neutral" pnames_one0 pnames_one1 "${kr_neutral}"
write pnames_all0 '{"properties":{"cm":{"allOf":[{"propertyNames":{"enum":["A","B"]}},{"propertyNames":{"enum":["B","C"]}}]}}}'
write pnames_all1 '{"properties":{"cm":{"propertyNames":{"enum":["A"]},"allOf":[{"propertyNames":{"enum":["A","B"]}}]}}}'
write pnames_one_node '{"properties":{"cm":{"propertyNames":{"enum":["A"]}}}}'
check "two propertyNames under allOf introduced: neutral" pnames_plain pnames_all0 "${kr_neutral}"
check "propertyNames on the block and under allOf introduced: neutral" pnames_plain pnames_all1 "${kr_neutral}"
check "propertyNames gains a second node under allOf: neutral" pnames_one_node pnames_all1 "${kr_neutral}"
write pnames_dup '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A","B"]},{"enum":["B","C"]},{"pattern":"^X"},{"pattern":"^X"}]}}}}'
check "anyOf names and patterns repeated across members are listed once" pnames_plain pnames_dup '- `cm` now accepts only the keys its schema lists: `A`, `B`, `C`, plus keys matching `^X`; any other key fails validation'

# Root value rules and non-object roots.
write rv_enum '{"enum":["a","b"]}'
write rv_const '{"const":"a"}'
write rv_none '{"type":"object"}'
check "root enum -> root const: neutral" rv_enum rv_const '- `(root)` changed which values it accepts (see the raw diff)'
check "root enum removed still reads as lifted" rv_enum rv_none '- `(root)` no longer restricts its values to a fixed list'
write nr_obj '{"properties":{"a":{}}}'
write nr_true 'true'
write nr_str '"s"'
write nr_arr '[1,2]'
for r in true str arr; do
  check "root ${r} -> schema object" "nr_${r}" nr_obj '- Keys the schema now declares: `a`'
  check "schema object -> root ${r}" nr_obj "nr_${r}" '- Keys the schema no longer declares: `a`'
  check "root ${r} unchanged" "nr_${r}" "nr_${r}" ''
done
check "root true -> additionalProperties false" nr_true rk_ap '- `(root)` now rejects keys its schema does not declare
- Keys the schema now declares: `a`, `b`'
check "root string -> propertyNames enum" nr_str rk_enum '- `(root)` now accepts only the keys its schema lists: `a`, `b`; any other key fails validation'
check "root array -> true" nr_arr nr_true ''

# propertyNames false is a propertyNames node too: with another node on the same values path, all apply.
write pf_none '{"properties":{"cm":{"type":"object"}}}'
write pf_blk '{"properties":{"cm":{"propertyNames":false,"allOf":[{"propertyNames":{"enum":["a"]}}]}}}'
check "propertyNames false next to an allOf propertyNames enum: neutral" pf_none pf_blk "${kr_neutral}"
write pf_all1 '{"properties":{"cm":{"allOf":[{"propertyNames":false},{"propertyNames":{"enum":["a"]}}]}}}'
write pf_all2 '{"properties":{"cm":{"allOf":[{"propertyNames":false},{"propertyNames":{"enum":["a","b"]}}]}}}'
check "propertyNames false and an enum in two allOf members, enum widened: neutral" pf_all1 pf_all2 "${kr_neutral}"

# Guards pinned by one test each: a non-array enum or non-string pattern in an anyOf member, an enum
# in an array-typed root, and properties literally named unevaluatedProperties and maxProperties.
write gd_none '{"properties":{"cm":{"type":"object"}}}'
write gd_enum_str '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":"A"},{"enum":["B"]}]}}}}'
check "anyOf member whose enum is not an array: neutral" gd_none gd_enum_str "${kr_neutral}"
write gd_pat_num '{"properties":{"cm":{"propertyNames":{"anyOf":[{"pattern":5},{"enum":["B"]}]}}}}'
check "anyOf member whose pattern is not a string: neutral" gd_none gd_pat_num "${kr_neutral}"
write gd_root_enum '{"enum":["a","b"]}'
write gd_root_items '{"type":"array","items":{"enum":["a","b"]}}'
check "root enum moved into array items: neutral" gd_root_enum gd_root_items '- `(root)` changed which values it accepts (see the raw diff)'
write gd_apf '{"properties":{"o":{"properties":{"a":{}},"additionalProperties":false}}}'
write gd_uef_name '{"properties":{"o":{"properties":{"a":{},"unevaluatedProperties":false}}}}'
check "a property named unevaluatedProperties is not the keyword" gd_apf gd_uef_name '- `o` now accepts keys its schema does not declare'
write gd_mp_name '{"properties":{"o":{"properties":{"a":{},"maxProperties":0}}}}'
check "a property named maxProperties is not the keyword" gd_apf gd_mp_name '- `o` now accepts keys its schema does not declare'

# A false root accepts no key, so no key-rule line for the root (as for a nested block turned false).
write fr_pnames_false '{"propertyNames":false}'
write fr_false 'false'
check "root propertyNames false -> root false: no root key line" fr_pnames_false fr_false ''
write fr_apf '{"additionalProperties":false}'
check "root additionalProperties false -> root false: no root key line" fr_apf fr_false ''
write fr_true 'true'
check "root propertyNames false -> root true: still lifted" fr_pnames_false fr_true '- `(root)` no longer restricts which keys it accepts'
write fr_n_old '{"properties":{"o":{"propertyNames":false}}}'
write fr_n_new '{"properties":{"o":false}}'
check "nested propertyNames false -> false: only the dropped key" fr_n_old fr_n_new '- Keys the schema no longer declares: `o`'

# An unreadable rule must not leak its names into the declared-keys line, and oneOf next to enum stays unreadable.
write ul_old '{"properties":{"cm":{"type":"object"}}}'
write ul_a '{"properties":{"cm":{"properties":{"A":{}},"propertyNames":{"enum":["A"],"pattern":"^A"}}}}'
check "unreadable rule (enum and pattern): neutral, declared key still listed" ul_old ul_a '- `cm` changed the rule for which key names it accepts (see the raw diff)
- Keys the schema now declares: `cm.A`'
write ul_b '{"properties":{"cm":{"propertyNames":{"enum":["A"],"oneOf":[{"enum":["B"]},{"enum":["C"]}]}}}}'
check "enum next to oneOf is unreadable: neutral" ul_old ul_b '- `cm` changed the rule for which key names it accepts (see the raw diff)'

# A rule that turns unreadable (or stops being named) must not hide the declared-keys line for keys the
# neutral line does not name, and a lone propertyNames false is not a rule to misread.
write dk_o1 '{"properties":{"c":{"propertyNames":{"anyOf":[{"enum":["A","B"]},{"pattern":"^X_"}]},"properties":{"A":{},"B":{}}}}}'
write dk_n1 '{"properties":{"c":{"propertyNames":{"anyOf":[{"enum":["A","B"],"description":"core keys"},{"pattern":"^X_"}]},"properties":{"A":{}}}}}'
check "readable -> unreadable anyOf member: neutral and the dropped key still listed" dk_o1 dk_n1 '- `c` changed the rule for which key names it accepts (see the raw diff)
- Keys the schema no longer declares: `c.B`'
write dk_o2 '{"properties":{"c":{"propertyNames":{"oneOf":[{"enum":["A"]},{"pattern":"^X_"}]},"properties":{"A":{}}}}}'
write dk_n2 '{"properties":{"c":{"propertyNames":{"anyOf":[{"enum":["A","B"]},{"pattern":"^X_"}]},"properties":{"A":{},"B":{}}}}}'
check "unreadable -> readable: neutral and the added key still listed" dk_o2 dk_n2 '- `c` changed the rule for which key names it accepts (see the raw diff)
- Keys the schema now declares: `c.B`'
write dk_o3 '{"properties":{"c":{"propertyNames":{"enum":["A","B"]},"properties":{"A":{},"B":{}}}}}'
write dk_n3 '{"properties":{"c":{"propertyNames":{"enum":["A","B"]},"allOf":[{"propertyNames":{"enum":["A"]}}]}}}'
check "second propertyNames node added: neutral and the dropped keys still listed" dk_o3 dk_n3 '- `c` changed the rule for which key names it accepts (see the raw diff)
- Keys the schema no longer declares: `c.A`, `c.B`'
write lf_o '{"properties":{"c":{"propertyNames":false}}}'
write lf_n '{"properties":{"c":{"propertyNames":{"enum":["a"]}}}}'
check "lone propertyNames false -> enum: a rule introduced" lf_o lf_n '- `c` now accepts only the keys its schema lists: `a`; any other key fails validation'
write lf_np '{"properties":{"c":{"propertyNames":{"pattern":"^a"}}}}'
check "lone propertyNames false -> pattern: a rule introduced" lf_o lf_np '- `c` now accepts only keys matching: `^a`; any other key fails validation'
write lf_none '{"properties":{"c":{}}}'
check "lone propertyNames false removed: no longer restricts" lf_o lf_none '- `c` no longer restricts which keys it accepts'
check "propertyNames false -> false: nothing" lf_o lf_o ''
write lf_two '{"properties":{"c":{"propertyNames":{"enum":["a"]},"allOf":[{"propertyNames":false}]}}}'
check "propertyNames false -> enum plus allOf false: neutral" lf_o lf_two '- `c` changed the rule for which key names it accepts (see the raw diff)'

# additionalProperties false left only under then, and under dependentSchemas, still limits the keys.
write ap_o '{"properties":{"o":{"propertyNames":{"enum":["a"]},"properties":{"a":{}}}}}'
write ap_then '{"properties":{"o":{"properties":{"a":{}},"if":{"required":["a"]},"then":{"additionalProperties":false}}}}'
check "propertyNames enum lifted, additionalProperties false remains under then: neutral" ap_o ap_then '- `o` changed the rule for which key names it accepts (see the raw diff)'
write ap_strict '{"properties":{"o":{"properties":{"a":{}},"additionalProperties":false}}}'
write ap_dep '{"properties":{"o":{"properties":{"a":{}},"dependentSchemas":{"a":{"additionalProperties":false}}}}}'
check "additionalProperties false moved under dependentSchemas: neutral" ap_strict ap_dep '- `o` changed the rule for which key names it accepts (see the raw diff)'
write ap_cont '{"properties":{"o":{"properties":{"a":{}},"contains":{"additionalProperties":false}}}}'
check "additionalProperties false moved under contains: neutral" ap_strict ap_cont '- `o` changed the rule for which key names it accepts (see the raw diff)'

# Issue #135, item 1: a removed name a new pattern still accepts, or an added name an old pattern already accepted.
nk='- `cm` changed the rule for which key names it accepts (see the raw diff)'
write ip_o '{"properties":{"cm":{"propertyNames":{"enum":["A","B"]}}}}'
write ip_n '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A"]},{"pattern":"^B"}]}}}}'
check "removed name a new pattern accepts: neutral" ip_o ip_n "${nk}"
write ip_o2 '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A"]},{"pattern":"^X_"}]}}}}'
write ip_n2 '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A","X_1"]},{"pattern":"^X_"}]}}}}'
check "added name an old pattern accepted: neutral" ip_o2 ip_n2 "${nk}"
write ip_re_o '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A"]},{"pattern":"(?<=x"}]}}}}'
write ip_re_n '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A","B"]},{"pattern":"(?<=x"}]}}}}'
check "pattern jq cannot compile: neutral" ip_re_o ip_re_n "${nk}"
write ip_n3 '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A","Z"]},{"pattern":"^X_"}]}}}}'
check "added name no pattern matches: still named" ip_o2 ip_n3 '- `cm` now accepts: `Z`'

# Issue #135, item 2: "now accepts: X" when another key limit of the block still rejects X.
write ak_o '{"properties":{"cm":{"propertyNames":{"enum":["A"]},"additionalProperties":false,"properties":{"A":{}}}}}'
write ak_n '{"properties":{"cm":{"propertyNames":{"enum":["A","X"]},"additionalProperties":false,"properties":{"A":{}}}}}'
check "added name additionalProperties false does not declare: neutral" ak_o ak_n "${nk}"
write ak_n2 '{"properties":{"cm":{"propertyNames":{"enum":["A","X"]},"additionalProperties":false,"properties":{"A":{},"X":{}}}}}'
check "added name additionalProperties false declares: still named" ak_o ak_n2 '- `cm` now accepts: `X`'
write ak_po '{"properties":{"cm":{"propertyNames":{"enum":["A"]}}}}'
write ak_uef '{"properties":{"cm":{"propertyNames":{"enum":["A","X"]},"unevaluatedProperties":false}}}'
check "added name next to unevaluatedProperties false: neutral" ak_po ak_uef "${nk}"
write ak_mp0 '{"properties":{"cm":{"propertyNames":{"enum":["A","X"]},"maxProperties":0}}}'
check "added name next to maxProperties 0: neutral" ak_po ak_mp0 "${nk}"
write ak_pf '{"properties":{"cm":{"propertyNames":{"enum":["A","X"]},"properties":{"X":false}}}}'
check "added name declared false: neutral" ak_po ak_pf "${nk}"

# Issue #135, item 3: prefixItems, additionalItems, unevaluatedItems and unevaluatedProperties are not the parent block.
write pi_o '{"properties":{"o":{"type":"array","prefixItems":[{"properties":{"x":{}}}]}}}'
write pi_n '{"properties":{"o":{"type":"array","prefixItems":[{"properties":{"x":{}},"required":["x"]}]}}}'
check "required under prefixItems: not read on the parent" pi_o pi_n ''
write ai_o '{"properties":{"o":{"type":"array","additionalItems":{"properties":{"x":{}}}}}}'
write ai_n '{"properties":{"o":{"type":"array","additionalItems":{"properties":{"x":{}},"required":["x"]}}}}'
check "required under additionalItems: not read on the parent" ai_o ai_n ''
write ui_o '{"properties":{"o":{"type":"array","unevaluatedItems":{"properties":{"x":{}}}}}}'
write ui_n '{"properties":{"o":{"type":"array","unevaluatedItems":{"properties":{"x":{}},"required":["x"]}}}}'
check "required under unevaluatedItems: not read on the parent" ui_o ui_n ''
write up_o '{"properties":{"o":{"properties":{"x":{}}}}}'
write up_n '{"properties":{"o":{"properties":{"x":{}},"unevaluatedProperties":{"required":["x"]}}}}'
check "required under unevaluatedProperties: not read on the parent" up_o up_n ''
write it_o '{"properties":{"o":{"type":"array","items":{"properties":{"x":{}}}}}}'
write it_n '{"properties":{"o":{"type":"array","items":{"properties":{"x":{}},"required":["x"]}}}}'
check "required under items: still read on the item" it_o it_n '- `o[]` now requires: `x` (a release fails validation unless the chart values.yaml or the release values set them; a release value of null removes the chart default)'

# Issue #135, item 4: false subschemas, not and type changes still limit the keys.
nko='- `o` changed the rule for which key names it accepts (see the raw diff)'
write bf_o '{"properties":{"o":{"propertyNames":{"enum":["a"]}}}}'
write bf_not '{"properties":{"o":{"not":{}}}}'
check "propertyNames lifted to not {}: neutral" bf_o bf_not "${nko}"
write bf_pf '{"properties":{"o":{"properties":{"b":false}}}}'
check "propertyNames lifted, properties b false: neutral" bf_o bf_pf "${nko}"
write bf_pp '{"properties":{"o":{"patternProperties":{".*":false}}}}'
check "propertyNames lifted, patternProperties false: neutral" bf_o bf_pp "${nko}"
write bf_ds '{"properties":{"o":{"dependentSchemas":{"b":false}}}}'
check "propertyNames lifted, dependentSchemas false: neutral" bf_o bf_ds "${nko}"
write bf_apn '{"properties":{"o":{"additionalProperties":{"not":{}}}}}'
check "propertyNames lifted, additionalProperties not {}: neutral" bf_o bf_apn "${nko}"
write bf_arr '{"properties":{"o":{"type":"array","items":{}}}}'
check "propertyNames lifted, block turned into an array: neutral" bf_o bf_arr "${nko}"
write bf_apf '{"properties":{"o":{"additionalProperties":false}}}'
check "additionalProperties false lifted to not {}: neutral" bf_apf bf_not "${nko}"
write bf_pre '{"properties":{"o":{"type":"array","prefixItems":[{}]}}}'
check "additionalProperties false lifted, block turned into a prefixItems array: neutral" bf_apf bf_pre "${nko}"
write bf_open '{"properties":{"o":{}}}'
check "additionalProperties false really lifted: still named" bf_apf bf_open '- `o` now accepts keys its schema does not declare'
write bf_obj '{"properties":{"o":{"type":["object","null"]}}}'
check "propertyNames lifted, type still allows object: still named" bf_o bf_obj '- `o` no longer restricts which keys it accepts'

# Issue #135, item 5: only the propertyNames keyword hides a subtree, and a nested one is not read.
write pnm_o '{"properties":{"propertyNames":{"properties":{"z":{"propertyNames":{"enum":["a"]}}}}}}'
write pnm_n '{"properties":{"propertyNames":{"properties":{"z":{}}}}}'
check "property named propertyNames keeps its subtree" pnm_o pnm_n '- `propertyNames.z` no longer restricts which keys it accepts'
write pnm_req_o '{"properties":{"propertyNames":{"properties":{"z":{}}}}}'
write pnm_req_n '{"properties":{"propertyNames":{"properties":{"z":{}},"required":["z"]}}}'
check "required under a property named propertyNames is read" pnm_req_o pnm_req_n '- `propertyNames` now requires: `z` (a release fails validation unless the chart values.yaml or the release values set them; a release value of null removes the chart default)'
write nn_o '{"properties":{"c":{"propertyNames":{"propertyNames":{"enum":["a"]}}}}}'
write nn_n '{"properties":{"c":{"propertyNames":{}}}}'
check "propertyNames nested in propertyNames is not read as a rule" nn_o nn_n "- \`c\` changed the rule for which key names it accepts (see the raw diff)"

# Added patterns and introduced rules follow the same key-limit check; tuple positions keep their own path.
write klim_pat '{"properties":{"cm":{"propertyNames":{"anyOf":[{"enum":["A"]},{"pattern":"^X"}]},"additionalProperties":false,"properties":{"A":{}}}}}'
check "added pattern next to additionalProperties false: neutral" ak_o klim_pat "${nk}"
write klim_intro_o '{"properties":{"cm":{"additionalProperties":false,"properties":{"A":{}}}}}'
check "rule introduced with a name additionalProperties false does not declare: neutral" klim_intro_o ak_n "${nk}"
write klim_intro_o2 '{"properties":{"cm":{"additionalProperties":false,"properties":{"A":{},"X":{}}}}}'
check "rule introduced with declared names: still named" klim_intro_o2 ak_n2 '- `cm` now accepts only the keys its schema lists: `A`, `X`; any other key fails validation'
write tuple_o '{"properties":{"o":{"type":"array","items":[{}],"additionalItems":{"properties":{"mode":{}}}}}}'
write tuple_n '{"properties":{"o":{"type":"array","items":[{"properties":{"mode":{"enum":["a"]}}}],"additionalItems":{"properties":{"mode":{}}}}}}'
check "enum on a tuple position is not a rule on every item" tuple_o tuple_n ''
write tuple_ro '{"properties":{"o":{"type":"array","items":[{"properties":{"x":{}}}]}}}'
write tuple_rn '{"properties":{"o":{"type":"array","items":[{"properties":{"x":{}},"required":["x"]}]}}}'
check "required on an items-array tuple position: not reported" tuple_ro tuple_rn ''
write klim_dk_o '{"properties":{"cm":{"additionalProperties":false,"properties":{"A":{}}}}}'
write klim_dk_n '{"properties":{"cm":{"additionalProperties":false,"properties":{"A":{},"X":{}},"propertyNames":{"anyOf":[{"enum":["A","X"]},{"pattern":"^Y"}]}}}}'
check "neutral introduced rule keeps the declared-keys line" klim_dk_o klim_dk_n "${nk}"$'\n- Keys the schema now declares: `cm.X`'
write pfalse_apf '{"properties":{"o":{"properties":{"a":{},"b":false},"additionalProperties":false}}}'
write pfalse_open '{"properties":{"o":{"properties":{"a":{},"b":false}}}}'
check "additionalProperties false lifted next to a false property: still named" pfalse_apf pfalse_open '- `o` now accepts keys its schema does not declare'

write cst_o '{"properties":{"o":{"type":"array","items":{"properties":{"a":{}},"additionalProperties":false}}}}'
write cst_n '{"properties":{"o":{"type":"array","prefixItems":[{"const":{"a":1}}],"items":false}}}'
check "additionalProperties false lifted to a const item: neutral" cst_o cst_n '- `o[]` changed the rule for which key names it accepts (see the raw diff)
- Keys the schema no longer declares: `o[].a`'

write ift_n '{"properties":{"o":{"if":{"required":["x"]},"then":false}}}'
check "propertyNames lifted to if/then false: neutral" bf_o ift_n "${nko}"
check "additionalProperties false lifted to if/then false: neutral" bf_apf ift_n "${nko}"
write alf_n '{"properties":{"o":{"allOf":[false]}}}'
check "propertyNames lifted to allOf false: neutral" bf_o alf_n "${nko}"
write anyfalse_n '{"properties":{"o":{"anyOf":[false,false]}}}'
check "propertyNames lifted to anyOf of false members: neutral" bf_o anyfalse_n "${nko}"

write nv_pnot '{"properties":{"o":{"properties":{"b":{"not":{}}}}}}'
check "propertyNames lifted, property b not {}: neutral" bf_o nv_pnot "${nko}"$'\n- Keys the schema now declares: `o.b`'
write nv_add '{"properties":{"cm":{"propertyNames":{"enum":["A","X"]},"properties":{"X":{"not":{}}}}}}'
check "added name declared as not {}: neutral" ak_po nv_add "${nk}"$'\n- Keys the schema now declares: `cm.X`'

for nvp in '{"anyOf":[false]}' '{"oneOf":[false]}' '{"enum":[]}' '{"allOf":[{"not":{}}]}'; do
  write nv_add2 '{"properties":{"cm":{"propertyNames":{"enum":["A","X"]},"properties":{"X":'"${nvp}"'}}}}'
  check "added name declared as ${nvp}: neutral" ak_po nv_add2 "${nk}"$'\n- Keys the schema now declares: `cm.X`'
done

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
