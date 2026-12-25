#!/usr/bin/env python3
"""Decide whether a bot chart-update pull request is a routine bump that may merge alone.

A routine bump merges once CI is green, without a human review; anything else keeps the
manual path. The rule fails closed: every condition below must hold, and an unexpected
shape is not routine.

The pull request's kind picks the rule. A head branch starting with DOCS_BRANCH_PREFIX is a
`docs` pull request, judged by the docs rule at the end of this docstring; any other head
branch is a `chart` bump, judged by this one:

    - when HEAD_SHA is set, the pull request's head and its last commit are that commit, so
      the verdict is about the exact commit the caller will act on (a later push is not judged);
    - the pull request targets BASE_BRANCH and is not a legacy chart line patch;
    - the sender reported no new environment variables (title `fix(`, no attention note,
      every "New Env Vars" cell is `-`);
    - every commit is CI_COMMITTER's, signed and verified, so nobody pushed on top;
    - only <CHARTS_PATH>/<chart>/Chart.yaml and <CHARTS_PATH>/<chart>/values.yaml are modified,
      plus README_PATH (the version table of the repository README) when its diff is only
      version cells of existing table rows, raised to a version this bump sets (check_readme);
    - every Chart.yaml and values.yaml read (base and head) is one Helm and PyYAML read alike:
      no merge key, no duplicate key, no explicit tag, no plain scalar go-yaml v2 resolves
      otherwise (`12:00`, `y`, `1e3`, a timestamp; see StrictLoader);
    - Chart.yaml differs only in appVersion and description;
    - values.yaml differs only in leaves whose path ends in image.tag, none added or removed
      (an empty tag stands for the chart's appVersion);
    - every changed version goes to a plain X.Y.Z on the same major, strictly higher than the old
      one. The old one is a plain X.Y.Z or a beta or rc of one (X.Y.Z-beta.N, X.Y.Z-rc.N), which
      is lower than X.Y.Z itself, so 1.2.0-rc.1 -> 1.2.0 is an upgrade. Promoting a pre-release
      to stable is routine; a move to a pre-release (stable -> beta/rc, or between pre-releases),
      a downgrade or a major bump goes to a human.

The docs rule (a bot pull request that only adds or edits Markdown under a chart's docs
directory, such as a generated upgrade guide):

    - the same head pin and complete commit list as above;
    - the pull request targets BASE_BRANCH and its title starts with `docs:` or `docs(`;
    - every commit is CI_COMMITTER's, signed and verified;
    - every file is added or modified (never removed or renamed) and is
      <CHARTS_PATH>/<chart>/<DOCS_DIR>/<name>.md, all of one chart.

Environment:
    GITHUB_REPOSITORY   owner/repo the pull request belongs to
    PR_NUMBER           pull request to classify
    CI_COMMITTER        login every commit must be authored and committed by (required)
    BASE_BRANCH         branch a routine bump must target (default: main)
    CHARTS_PATH         directory holding <chart>/Chart.yaml and <chart>/values.yaml
                        (default: charts; `.` for charts at the repository root)
    HEAD_SHA            optional 40-character commit the pull request head must be
    DOCS_BRANCH_PREFIX  head branch prefix of the bot's docs pull requests
                        (default: release/upgrade-doc-; never matches when empty)
    DOCS_DIR            directory under <chart>/ holding the docs (default: docs;
                        `.` for Markdown directly under <chart>/)
    README_PATH         repository README whose version table the bump may update (default:
                        README.md; empty turns the exemption off)

Calls `gh api` (GH_TOKEN) and writes routine, reason, chart and kind to GITHUB_OUTPUT. reason is
empty when the bump is routine. Any error other than "not routine" (a missing setting, an
API failure, an unparsable file) exits non-zero, which the caller treats as "needs a human".
"""

import datetime
import json
import math
import os
import re
import subprocess
import sys
from typing import NamedTuple

try:
    import yaml
except ImportError:  # pragma: no cover - depends on the runner image
    sys.stderr.write(
        "::error::chart-bump-classify needs PyYAML (`import yaml`), which the GitHub-hosted "
        "ubuntu runners ship; install python3-yaml on this runner\n"
    )
    sys.exit(1)

FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
# The pre-releases a bump may promote to stable: X.Y.Z-beta.N or X.Y.Z-rc.N.
PRERELEASE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)-(beta|rc)\.(\d+)$")
ENV_VARS_ROW = re.compile(r"^\|\s*[^|]+\|\s*[^|]+\|\s*([^|]*?)\s*\|\s*$")

DEFAULT_BASE_BRANCH = "main"
DEFAULT_CHARTS_PATH = "charts"
DEFAULT_DOCS_BRANCH_PREFIX = "release/upgrade-doc-"
DEFAULT_DOCS_DIR = "docs"
DEFAULT_README_PATH = "README.md"
KIND_CHART = "chart"
KIND_DOCS = "docs"


class NotRoutine(Exception):
    pass


class AmbiguousYaml(Exception):
    """A document PyYAML and Helm may read differently: a merge key, a duplicate key, an
    explicit tag, or a plain scalar the two resolvers do not agree on."""


class ConfigError(Exception):
    pass


class Settings(NamedTuple):
    base_branch: str
    charts_path: str  # normalized: no leading ./ or /, no trailing /; "" is the repository root
    ci_committer: str
    chart_file: object  # compiled regex: group 1 is the chart name
    head_sha: str = ""  # when set, the pull request head and its last commit must be this commit
    docs_branch_prefix: str = DEFAULT_DOCS_BRANCH_PREFIX  # "" turns the docs kind off
    docs_file: object = None  # compiled regex: group 1 is the chart name
    readme_path: str = DEFAULT_README_PATH  # "" turns the README exemption off

    def chart_yaml(self, chart):
        return f"{self.charts_path}/{chart}/Chart.yaml" if self.charts_path else f"{chart}/Chart.yaml"


def normalize_charts_path(raw, default=DEFAULT_CHARTS_PATH):
    path = (raw or "").strip() or default
    while path.startswith("./"):
        path = path[2:]
    path = path.strip("/")
    return "" if path in ("", ".") else path


def docs_file_pattern(charts_path, docs_dir):
    """<charts_path>/<chart>/<docs_dir>/<name>.md; group 1 is the chart name."""
    prefix = re.escape(charts_path) + "/" if charts_path else ""
    middle = re.escape(docs_dir) + "/" if docs_dir else ""
    return re.compile(rf"^{prefix}([^/]+)/{middle}[^/]+\.md$")


def load_settings(env=None):
    env = os.environ if env is None else env
    committer = (env.get("CI_COMMITTER") or "").strip()
    if not committer:
        raise ConfigError("CI_COMMITTER is not set: name the login every bump commit must come from")
    base = (env.get("BASE_BRANCH") or "").strip() or DEFAULT_BASE_BRANCH
    charts_path = normalize_charts_path(env.get("CHARTS_PATH"))
    prefix = re.escape(charts_path) + "/" if charts_path else ""
    chart_file = re.compile(rf"^{prefix}([^/]+)/(Chart|values)\.yaml$")
    head_sha = (env.get("HEAD_SHA") or "").strip().lower()
    if head_sha and not FULL_SHA.match(head_sha):
        raise ConfigError(f"HEAD_SHA {head_sha!r} is not a 40-character commit SHA")
    # Unset falls back to the default; set to empty (or blank) turns the docs kind off, since an
    # empty prefix would match every branch.
    raw_prefix = env.get("DOCS_BRANCH_PREFIX")
    docs_prefix = DEFAULT_DOCS_BRANCH_PREFIX if raw_prefix is None else raw_prefix.strip()
    docs_dir = normalize_charts_path(env.get("DOCS_DIR"), DEFAULT_DOCS_DIR)
    if ".." in docs_dir.split("/"):
        raise ConfigError(f"DOCS_DIR {docs_dir!r} must stay inside the chart directory")
    raw_readme = env.get("README_PATH")
    readme_path = normalize_charts_path(DEFAULT_README_PATH if raw_readme is None else raw_readme, "")
    return Settings(base, charts_path, committer, chart_file, head_sha,
                    docs_prefix, docs_file_pattern(charts_path, docs_dir), readme_path)


# Helm reads values.yaml and Chart.yaml through sigs.k8s.io/yaml, which runs go-yaml v2 and
# then turns the result into JSON. PyYAML resolves plain scalars by YAML 1.1 rules that are
# close to go-yaml v2's but not the same, so two texts PyYAML loads alike can mean two things
# to Helm (`12:00` and `720`, `y` and `"y"`). The comparison is only sound on documents both
# read the same way; everything else fails closed.
GO_YAML_V2_MAP = {
    **{s: True for s in ("y", "Y", "yes", "Yes", "YES", "true", "True", "TRUE", "on", "On", "ON")},
    **{s: False for s in ("n", "N", "no", "No", "NO", "false", "False", "FALSE", "off", "Off", "OFF")},
    **{s: None for s in ("", "~", "null", "Null", "NULL")},
    **{s: math.nan for s in (".nan", ".NaN", ".NAN")},
    **{s: math.inf for s in (".inf", ".Inf", ".INF", "+.inf", "+.Inf", "+.INF")},
    **{s: -math.inf for s in ("-.inf", "-.Inf", "-.INF")},
}
GO_YAML_V2_FLOAT = re.compile(r"^[-+]?(\.[0-9]+|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?$")
# strconv.ParseFloat on a scalar starting with ".": underscores only between digits.
GO_PARSE_FLOAT_DOT = re.compile(r"^\.[0-9](_?[0-9])*([eE][-+]?[0-9](_?[0-9])*)?$")
GO_INT_DIGITS = {2: "01", 8: "01234567", 10: "0123456789", 16: "0123456789abcdefABCDEF"}
INT64_MIN, UINT64_MAX = -(2**63), 2**64 - 1
MERGE_TAG = "tag:yaml.org,2002:merge"
# The only float spelling the strict loader accepts: both resolvers read it as the same number.
PLAIN_DECIMAL = re.compile(r"^-?(0|[1-9][0-9]*)\.[0-9]+$")
VALUE_TAG = "tag:yaml.org,2002:value"
STR_TAG = "tag:yaml.org,2002:str"


class _NotGoNumber(Exception):
    pass


def _go_parse_int(text, signed):
    """strconv.ParseInt/ParseUint(text, 0, 64), the underscores already stripped."""
    sign, body = 1, text
    if signed and body[:1] in ("+", "-"):
        sign, body = (-1 if body[0] == "-" else 1), body[1:]
    base = 10
    if body[:2] in ("0x", "0X"):
        base, body = 16, body[2:]
    elif body[:2] in ("0b", "0B"):
        base, body = 2, body[2:]
    elif body[:2] in ("0o", "0O"):
        base, body = 8, body[2:]
    elif body[:1] == "0" and len(body) > 1:
        base, body = 8, body[1:]
    if not body or any(c not in GO_INT_DIGITS[base] for c in body):
        raise _NotGoNumber
    value = sign * int(body, base)
    if (signed and not INT64_MIN <= value <= 2**63 - 1) or (not signed and value > UINT64_MAX):
        raise _NotGoNumber
    return value


def go_yaml_v2_resolve(text):
    """What go-yaml v2 (resolve.go) makes of a plain scalar: None, a bool, an int, a float or
    the string itself. A timestamp stays a string, as v2 does when decoding into interface{}."""
    if text in GO_YAML_V2_MAP:
        return GO_YAML_V2_MAP[text]
    hint = text[:1]
    if hint == ".":
        if GO_PARSE_FLOAT_DOT.match(text):
            return float(text.replace("_", ""))
        return text
    if hint not in tuple("+-0123456789"):
        return text
    plain = text.replace("_", "")
    for signed in (True, False):
        try:
            return _go_parse_int(plain, signed)
        except _NotGoNumber:
            pass
    if GO_YAML_V2_FLOAT.match(plain):
        value = float(plain)
        if not math.isinf(value):  # strconv.ParseFloat fails with ErrRange on overflow
            return value
    for prefix, sign in (("0b", 1), ("-0b", -1)):
        digits = plain[len(prefix):]
        if plain.startswith(prefix) and digits and set(digits) <= set("01"):
            value = sign * int(digits, 2)
            if INT64_MIN <= value <= UINT64_MAX:
                return value
    return text


def same_scalar(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, float) and math.isnan(a):
        return math.isnan(b)
    return a == b


def helm_key(name):
    """The JSON key sigs.k8s.io/yaml writes for a mapping key: `1:` and `"1":`, or `true:` and
    `"true":`, are one key to Helm even though PyYAML keeps them apart."""
    if isinstance(name, bool):
        return "true" if name else "false"
    if isinstance(name, int):
        return str(name)
    if isinstance(name, str):
        return name
    raise AmbiguousYaml(f"uses a {type(name).__name__} mapping key {name!r}")


class StrictLoader(yaml.SafeLoader):
    """A SafeLoader that refuses what PyYAML and Helm may read differently: merge keys
    (precedence differs), duplicate keys (by Python equality, which also catches `true:`
    beside `1:`, or by the key Helm writes), explicit tags, and plain scalars go-yaml v2
    resolves to another value or type (`12:00`, `y`, `1e3`, `0o17`, timestamps)."""

    def _refuse_tag(self, start_event_class):
        event = self.peek_event()
        if isinstance(event, start_event_class) and event.tag is not None:
            mark = event.start_mark
            raise AmbiguousYaml(f"uses an explicit tag {event.tag} (line {mark.line + 1})")

    def compose_scalar_node(self, anchor):
        self._refuse_tag(yaml.ScalarEvent)
        return super().compose_scalar_node(anchor)

    def compose_sequence_node(self, anchor):
        self._refuse_tag(yaml.SequenceStartEvent)
        return super().compose_sequence_node(anchor)

    def compose_mapping_node(self, anchor):
        self._refuse_tag(yaml.MappingStartEvent)
        return super().compose_mapping_node(anchor)

    def construct_object(self, node, deep=False):
        value = super().construct_object(node, deep)
        if isinstance(node, yaml.ScalarNode) and node.style is None:
            if isinstance(value, (datetime.date, datetime.datetime)):
                raise AmbiguousYaml(f"has an ambiguous YAML 1.1 scalar {node.value} (a timestamp to PyYAML, a string to Helm)")
            # Floats are where the two resolvers keep disagreeing (exponents, overflow, a leading
            # dot, inf/nan spellings). Rather than chase every form, only a plain decimal is
            # accepted; any other float in either reading is not routine.
            if (isinstance(value, float) or isinstance(go_yaml_v2_resolve(node.value), float)) \
                    and not PLAIN_DECIMAL.match(node.value):
                raise AmbiguousYaml(f"has an ambiguous YAML 1.1 scalar {node.value} (only a plain decimal float is accepted)")
            if not same_scalar(value, go_yaml_v2_resolve(node.value)):
                raise AmbiguousYaml(f"has an ambiguous YAML 1.1 scalar {node.value} (PyYAML reads {value!r}, Helm {go_yaml_v2_resolve(node.value)!r})")
        return value

    def construct_mapping(self, node, deep=False):
        if not isinstance(node, yaml.MappingNode):
            return super().construct_mapping(node, deep)
        mapping, helm_keys = {}, {}
        for key_node, value_node in node.value:
            # A quoted "<<" is refused too: go-yaml v2 may still take it for a merge key.
            if key_node.tag == MERGE_TAG or (isinstance(key_node, yaml.ScalarNode) and key_node.value == "<<"):
                raise AmbiguousYaml(f"uses a merge key << (line {key_node.start_mark.line + 1})")
            if key_node.tag == VALUE_TAG:  # a plain `=` key is the string "=", as in SafeConstructor
                key_node.tag = STR_TAG
            name = self.construct_object(key_node, deep=deep)
            try:
                hash(name)
            except TypeError:
                raise AmbiguousYaml(f"uses an unhashable mapping key (line {key_node.start_mark.line + 1})")
            as_helm = helm_key(name)
            if name in mapping or as_helm in helm_keys:
                raise AmbiguousYaml(f"has a duplicate key {key_node.value} (line {key_node.start_mark.line + 1})")
            helm_keys[as_helm] = name
            mapping[name] = self.construct_object(value_node, deep=deep)
        return mapping


def load_yaml(text, name):
    """The document as Helm would read it, or NotRoutine when PyYAML might read it otherwise.
    A file that does not parse at all still raises yaml.YAMLError (the step fails)."""
    try:
        document = yaml.load(text, Loader=StrictLoader)  # noqa: S506 - StrictLoader is a SafeLoader
    except AmbiguousYaml as e:
        raise NotRoutine(f"{name} {e}") from None
    return {} if document is None else document


def key(name):
    """A path element for a mapping key. The key's type is part of it, so `1:` and `"1":` (or
    `true:` and `1:`, which Python hashes alike) stay apart."""
    return ("key", type(name).__name__, name)


def index(i):
    """A path element for a list position, never equal to a key element: a list turned into a
    map keyed "0", "1"... shows up as removed and added paths, not as the same leaves."""
    return ("index", "int", i)


IMAGE_TAG = (key("image"), key("tag"))


def render(path):
    """A path for a human: keys joined by dots, list positions in brackets, a key that is not a
    string shown with its type (`imagePullSecrets[0].name`, `ports.int:80`)."""
    out = ""
    for kind, type_name, value in path:
        if kind == "index":
            out += f"[{value}]"
        else:
            name = value if type_name == "str" else f"{type_name}:{value!r}"
            out += f".{name}" if out else name
    return out or "<document>"


def typed_keys(mapping):
    """A mapping re-keyed by key(): `true:` and `1:` are two keys here, one in a dict."""
    return {key(k): v for k, v in mapping.items()}


def same(a, b):
    """Equality that also compares types, all the way down. PyYAML loads `1` and `true` as
    values Python calls equal (1 == True, 0 == False, 1 == 1.0), and a template does not read
    them alike, so a change of type is a change."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        a_typed, b_typed = typed_keys(a), typed_keys(b)
        return a_typed.keys() == b_typed.keys() and all(same(a_typed[k], b_typed[k]) for k in a_typed)
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, float) and a == b:
        return math.copysign(1.0, a) == math.copysign(1.0, b)  # 0.0 and -0.0 render differently
    return a == b


def leaves(node, path=()):
    """Every scalar of a YAML document keyed by its path (a tuple of key()/index() elements).

    An empty map or list is a leaf too: adding or dropping `tls: []` changes what a
    template sees through hasKey, so it must show up in the comparison."""
    if isinstance(node, (dict, list)) and not node:
        return {path: node}
    if isinstance(node, dict):
        out = {}
        for name, value in node.items():
            out.update(leaves(value, path + (key(name),)))
        return out
    if isinstance(node, list):
        out = {}
        for i, value in enumerate(node):
            out.update(leaves(value, path + (index(i),)))
        return out
    return {path: node}


def check_version(where, old, new):
    new_m = SEMVER.match(str(new))
    if not new_m:
        raise NotRoutine(f"{where}: {old!r} -> {new!r} does not go to a plain X.Y.Z version")
    old_m = SEMVER.match(str(old))
    pre_m = None if old_m else PRERELEASE.match(str(old))
    if not old_m and not pre_m:
        raise NotRoutine(f"{where}: {old!r} -> {new!r} does not come from a plain X.Y.Z or a beta/rc of one")
    new_v = tuple(int(p) for p in new_m.groups())
    old_v = tuple(int(p) for p in (old_m or pre_m).groups()[:3])
    # A pre-release sorts below its own X.Y.Z, so the stable X.Y.Z it promotes to is an upgrade.
    if new_v < old_v or (new_v == old_v and not pre_m):
        raise NotRoutine(f"{where}: {old} -> {new} is not an upgrade")
    if new_v[0] != old_v[0]:
        raise NotRoutine(f"{where}: {old} -> {new} changes the major version")


def check_head(head_sha, pr_head, commits):
    """The verdict must be about head_sha: the pull request's head and the last commit of the
    commits list (read after the files) both have to be it, or a push landed in between."""
    if not head_sha:
        return
    if pr_head != head_sha:
        raise NotRoutine(f"pull request head is {str(pr_head)[:7]}, not the expected {head_sha[:7]}")
    last = commits[-1]["sha"] if commits else None
    if last != head_sha:
        raise NotRoutine(f"last commit is {str(last)[:7]}, not the expected head {head_sha[:7]}")


def check_commit_list(pr, commits):
    """The commits endpoint lists at most 250 commits, even paginated, so a longer pull request
    would be judged on part of its history. When main() read the pull request, the list must be
    complete (its length is the pull request's commit count) and end at the pull request head."""
    if "commit_count" not in pr:
        return
    if pr["commit_count"] != len(commits):
        raise NotRoutine(f"commit list has {len(commits)} of {pr['commit_count']} commits (the API caps it at 250)")
    last = commits[-1]["sha"] if commits else None
    if last != pr.get("head"):
        raise NotRoutine(f"last listed commit is {str(last)[:7]}, not the pull request head {str(pr.get('head'))[:7]}")


def check_metadata(pr, base_branch):
    if pr["base"] != base_branch:
        raise NotRoutine(f"base branch is {pr['base']}, not {base_branch}")
    title = pr["title"]
    if not title.startswith("fix("):
        raise NotRoutine(f"title {title!r} is not a fix( bump; feat( means new env vars")
    if "[legacy" in title:
        raise NotRoutine("legacy chart line patch")
    body = pr.get("body") or ""
    if "Attention" in body or "New environment variables" in body or "Legacy patch" in body:
        raise NotRoutine("pull request body carries an attention or legacy note")
    for line in body.splitlines():
        m = ENV_VARS_ROW.match(line.strip())
        if not m or line.strip().startswith("|--") or "New Env Vars" in line:
            continue
        if m.group(1) != "-":
            raise NotRoutine(f"components table lists new env vars: {m.group(1)}")


def check_commits(commits, ci_committer):
    if not commits:
        raise NotRoutine("pull request has no commits")
    for c in commits:
        author, committer = c.get("author"), c.get("committer")
        if author != ci_committer or committer != ci_committer:
            raise NotRoutine(f"commit {c['sha'][:7]} is by {author}/{committer}, not {ci_committer}")
        if not c.get("verified"):
            raise NotRoutine(f"commit {c['sha'][:7]} has no verified signature")


def kind_of(pr, settings):
    """docs when the head branch starts with the docs prefix, chart otherwise (also when the
    head branch is unknown, which keeps the chart rule, the stricter one, as the fallback)."""
    head_ref = pr.get("head_ref") or ""
    prefix = settings.docs_branch_prefix
    return KIND_DOCS if prefix and head_ref.startswith(prefix) else KIND_CHART


def check_docs_metadata(pr, base_branch):
    if pr["base"] != base_branch:
        raise NotRoutine(f"base branch is {pr['base']}, not {base_branch}")
    title = pr["title"]
    if not (title.startswith("docs:") or title.startswith("docs(")):
        raise NotRoutine(f"title {title!r} is not a docs: pull request")


def check_docs_files(files, docs_file):
    """Returns the chart name; every file must be an added or modified Markdown file under one
    chart's docs directory."""
    if not files:
        raise NotRoutine("pull request changes no files")
    charts = set()
    for f in files:
        m = docs_file.match(f["filename"])
        if not m:
            raise NotRoutine(f"{f['filename']} is outside the charts' docs Markdown")
        if f["status"] not in ("added", "modified"):
            raise NotRoutine(f"{f['filename']} is {f['status']}, not added or modified")
        charts.add(m.group(1))
    if len(charts) != 1:
        raise NotRoutine(f"pull request touches the docs of several charts: {sorted(charts)}")
    return charts.pop()


def classify_docs(pr, files, commits, settings):
    chart = ""
    try:
        check_head(settings.head_sha, pr.get("head"), commits)
        check_commit_list(pr, commits)
        check_docs_metadata(pr, settings.base_branch)
        check_commits(commits, settings.ci_committer)
        chart = check_docs_files(files, settings.docs_file)
    except NotRoutine as e:
        return False, str(e), chart
    return True, f"routine docs update of {chart}: {len(files)} Markdown file(s) by {settings.ci_committer}", chart


def check_files(files, chart_file, readme_path=""):
    """Returns the chart name; every file must be a modified Chart.yaml or values.yaml of one
    chart, or the modified readme_path (its content is judged by check_readme)."""
    if not files:
        raise NotRoutine("pull request changes no files")
    charts = set()
    for f in files:
        if readme_path and f["filename"] == readme_path:
            if f["status"] != "modified":
                raise NotRoutine(f"{f['filename']} is {f['status']}, not modified")
            continue
        m = chart_file.match(f["filename"])
        if not m:
            raise NotRoutine(f"{f['filename']} is outside Chart.yaml/values.yaml")
        if f["status"] != "modified":
            raise NotRoutine(f"{f['filename']} is {f['status']}, not modified")
        charts.add(m.group(1))
    if not charts:
        raise NotRoutine("pull request changes no Chart.yaml or values.yaml")
    if len(charts) != 1:
        raise NotRoutine(f"pull request touches several charts: {sorted(charts)}")
    return charts.pop()


def check_chart_yaml(base_text, head_text, versions=None):
    base, head = load_yaml(base_text, "Chart.yaml"), load_yaml(head_text, "Chart.yaml")
    rest = lambda d: {k: v for k, v in d.items() if k not in ("appVersion", "description")}
    if not same(rest(base), rest(head)):
        base_typed, head_typed = typed_keys(rest(base)), typed_keys(rest(head))
        changed = sorted(
            render((k,))
            for k in base_typed.keys() | head_typed.keys()
            if k not in base_typed or k not in head_typed or not same(base_typed[k], head_typed[k])
        )
        raise NotRoutine(f"Chart.yaml changes more than appVersion/description: {changed}")
    changes = 0
    if not same(base.get("appVersion"), head.get("appVersion")):
        check_version("Chart.yaml appVersion", base.get("appVersion"), head.get("appVersion"))
        if versions is not None:
            versions.add(str(head.get("appVersion")))
        changes += 1
    return changes


def check_values_yaml(base_text, head_text, base_app, head_app, versions=None):
    """base_app/head_app are the Chart.yaml appVersions: an empty image.tag means "use
    appVersion", so the bot pinning '' to the new appVersion is compared as that upgrade."""
    base, head = leaves(load_yaml(base_text, "values.yaml")), leaves(load_yaml(head_text, "values.yaml"))
    if set(base) != set(head):
        diff = sorted(render(p) for p in set(base) ^ set(head))
        raise NotRoutine(f"values.yaml adds or removes keys: {diff}")
    changes = 0
    for path in sorted(base):
        if same(base[path], head[path]):
            continue
        dotted = render(path)
        if path[-2:] != IMAGE_TAG:
            raise NotRoutine(f"values.yaml changes {dotted}, which is not an image tag")
        # Not every template defaults an empty tag to appVersion (a migrations image may follow
        # another component's tag), so '' is only read as appVersion when the bot pins it to
        # exactly the new appVersion, which is what the bot does.
        if base[path] in ("", None):
            if str(head[path]) != str(head_app):
                raise NotRoutine(f"values.yaml {dotted}: '' -> {head[path]!r} is not the new appVersion {head_app!r}")
            old = base_app
        else:
            old = base[path]
        new = head[path] if head[path] not in ("", None) else head_app
        if same(old, new):
            continue
        check_version(f"values.yaml {dotted}", old, new)
        if versions is not None:
            versions.add(str(new))
        changes += 1
    return changes


README_ROW = re.compile(r"^\|\s*`[^`|]+`\s*\|(?:[^|]*\|)+\s*$")


def check_readme(path, base_text, head_text, versions):
    """The README of a chart repository carries a version table (`| `<chart version>` | <app
    version> |`). The bot raises the app version cells there. Routine only when the two texts
    have the same lines but for table rows whose first cell (the chart version) is the same
    and whose other changed cells go from an older plain X.Y.Z (or beta/rc of one) to a plain
    X.Y.Z that this bump sets in Chart.yaml or values.yaml. Anything else is not routine."""
    base_lines, head_lines = base_text.split("\n"), head_text.split("\n")
    if len(base_lines) != len(head_lines):
        raise NotRoutine(f"{path} adds or removes lines")
    for n, (old_line, new_line) in enumerate(zip(base_lines, head_lines), 1):
        if old_line == new_line:
            continue
        if not (README_ROW.match(old_line.rstrip()) and README_ROW.match(new_line.rstrip())):
            raise NotRoutine(f"{path} line {n} changes more than a version table row")
        old_cells = [c.strip() for c in old_line.strip().strip("|").split("|")]
        new_cells = [c.strip() for c in new_line.strip().strip("|").split("|")]
        if len(old_cells) != len(new_cells) or old_cells[0] != new_cells[0]:
            raise NotRoutine(f"{path} line {n} changes the chart version or the number of columns")
        for old, new in zip(old_cells[1:], new_cells[1:]):
            if old == new:
                continue
            check_version(f"{path} line {n}", old, new)
            if new not in versions:
                raise NotRoutine(f"{path} line {n}: {new} is not a version this bump sets")


def classify(pr, files, commits, contents, settings=None):
    """pr carries base, title, body and (for the HEAD_SHA check) head, the head commit SHA.
    contents maps (path, "base"|"head") to the file text, and always holds the chart's
    Chart.yaml, changed or not. Returns (routine, reason, chart); the reason explains the
    verdict either way (main() writes it to the output only when not routine).

    settings defaults to load_settings() from the environment, so an unset CI_COMMITTER
    raises ConfigError instead of returning a verdict.

    A pr whose head_ref starts with the docs prefix is judged by the docs rule instead
    (kind_of); contents is not read for it."""
    settings = settings or load_settings()
    if kind_of(pr, settings) == KIND_DOCS:
        return classify_docs(pr, files, commits, settings)
    chart = ""
    try:
        check_head(settings.head_sha, pr.get("head"), commits)
        check_commit_list(pr, commits)
        check_metadata(pr, settings.base_branch)
        check_commits(commits, settings.ci_committer)
        chart = check_files(files, settings.chart_file, settings.readme_path)
        chart_yaml = settings.chart_yaml(chart)
        base_app = load_yaml(contents[(chart_yaml, "base")], "Chart.yaml").get("appVersion")
        head_app = load_yaml(contents[(chart_yaml, "head")], "Chart.yaml").get("appVersion")
        changes = 0
        versions = set()
        readme = None
        for f in files:
            base, head = contents[(f["filename"], "base")], contents[(f["filename"], "head")]
            if settings.readme_path and f["filename"] == settings.readme_path:
                readme = (base, head)
            elif f["filename"].endswith("/Chart.yaml"):
                changes += check_chart_yaml(base, head, versions)
            else:
                changes += check_values_yaml(base, head, base_app, head_app, versions)
        if changes == 0:
            raise NotRoutine("no version changed")
        if readme is not None:
            check_readme(settings.readme_path, readme[0], readme[1], versions)
    except NotRoutine as e:
        return False, str(e), chart
    return True, f"routine bump of {chart}: {changes} version(s) raised within the same major", chart


def one_line(text):
    """GITHUB_OUTPUT is line-based: a newline in a value would start a new output."""
    return " ".join(str(text).split())


def gh_api(path, raw=False, paginate=False):
    cmd = ["gh", "api", path]
    if raw:
        cmd += ["-H", "Accept: application/vnd.github.raw"]
    if paginate:
        cmd += ["--paginate", "--slurp"]
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def main():
    try:
        settings = load_settings()
    except ConfigError as e:
        sys.stderr.write(f"::error::{e}\n")
        return 1
    repo, number = os.environ["GITHUB_REPOSITORY"], os.environ["PR_NUMBER"]
    if not re.fullmatch(r"[1-9][0-9]*", number):
        sys.stderr.write(f"::error::PR_NUMBER {number!r} is not a pull request number\n")
        return 1
    p = json.loads(gh_api(f"repos/{repo}/pulls/{number}"))
    pr = {"base": p["base"]["ref"], "head": p["head"]["sha"], "head_ref": p["head"].get("ref") or "",
          "title": p["title"], "body": p["body"], "commit_count": p.get("commits")}
    kind = kind_of(pr, settings)
    # Commits are read last: a push after the pull request read shows up as a different last
    # commit, which check_head refuses when HEAD_SHA pins the commit.
    files = [f for page in json.loads(gh_api(f"repos/{repo}/pulls/{number}/files", paginate=True)) for f in page]
    commits = [
        {
            "sha": c["sha"],
            "author": (c.get("author") or {}).get("login"),
            "committer": (c.get("committer") or {}).get("login"),
            "verified": c["commit"]["verification"]["verified"],
        }
        for page in json.loads(gh_api(f"repos/{repo}/pulls/{number}/commits", paginate=True))
        for c in page
    ]
    chart_file = settings.chart_file
    # A docs pull request is judged on its file list alone: nothing is read for it.
    paths = set() if kind == KIND_DOCS else {
        f["filename"] for f in files if f["status"] == "modified" and chart_file.match(f["filename"])}
    # The chart's Chart.yaml is read even when unchanged: its appVersion resolves empty image tags.
    paths |= {settings.chart_yaml(chart_file.match(path).group(1)) for path in paths}
    # The README is read only when the bump modifies it (its version table).
    if kind != KIND_DOCS and settings.readme_path:
        paths |= {f["filename"] for f in files if f["status"] == "modified" and f["filename"] == settings.readme_path}
    contents = {}
    for path in paths:
        for side, sha in (("base", p["base"]["sha"]), ("head", p["head"]["sha"])):
            contents[(path, side)] = gh_api(f"repos/{repo}/contents/{path}?ref={sha}", raw=True)

    routine, reason, chart = classify(pr, files, commits, contents, settings)
    reason = one_line(reason)
    print(f"kind={kind} routine={routine}: {reason}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.write(
                f"routine={'true' if routine else 'false'}\n"
                f"reason={'' if routine else reason}\n"
                f"chart={one_line(chart)}\n"
                f"kind={kind}\n"
            )
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            verdict = "routine: merges when the checks are green" if routine else "needs human review"
            out.write(f"### Chart bump classification ({kind})\n\n**{verdict}**\n\n{reason}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
