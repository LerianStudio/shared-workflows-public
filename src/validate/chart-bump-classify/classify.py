#!/usr/bin/env python3
"""Decide whether a bot chart-update pull request is a routine bump that may merge alone.

A routine bump merges once CI is green, without a human review; anything else keeps the
manual path. The rule fails closed: every condition below must hold, and an unexpected
shape is not routine.

    - when HEAD_SHA is set, the pull request's head and its last commit are that commit, so
      the verdict is about the exact commit the caller will act on (a later push is not judged);
    - the pull request targets BASE_BRANCH and is not a legacy chart line patch;
    - the sender reported no new environment variables (title `fix(`, no attention note,
      every "New Env Vars" cell is `-`);
    - every commit is CI_COMMITTER's, signed and verified, so nobody pushed on top;
    - only <CHARTS_PATH>/<chart>/Chart.yaml and <CHARTS_PATH>/<chart>/values.yaml are modified;
    - Chart.yaml differs only in appVersion and description;
    - values.yaml differs only in leaves whose path ends in image.tag, none added or removed
      (an empty tag stands for the chart's appVersion);
    - every changed version is a plain X.Y.Z, strictly higher and on the same major.
      A downgrade or a major bump goes to a human.

Environment:
    GITHUB_REPOSITORY   owner/repo the pull request belongs to
    PR_NUMBER           pull request to classify
    CI_COMMITTER        login every commit must be authored and committed by (required)
    BASE_BRANCH         branch a routine bump must target (default: main)
    CHARTS_PATH         directory holding <chart>/Chart.yaml and <chart>/values.yaml
                        (default: charts; `.` for charts at the repository root)
    HEAD_SHA            optional 40-character commit the pull request head must be

Calls `gh api` (GH_TOKEN) and writes routine, reason and chart to GITHUB_OUTPUT. reason is
empty when the bump is routine. Any error other than "not routine" (a missing setting, an
API failure, an unparsable file) exits non-zero, which the caller treats as "needs a human".
"""

import json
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
ENV_VARS_ROW = re.compile(r"^\|\s*[^|]+\|\s*[^|]+\|\s*([^|]*?)\s*\|\s*$")

DEFAULT_BASE_BRANCH = "main"
DEFAULT_CHARTS_PATH = "charts"


class NotRoutine(Exception):
    pass


class ConfigError(Exception):
    pass


class Settings(NamedTuple):
    base_branch: str
    charts_path: str  # normalized: no leading ./ or /, no trailing /; "" is the repository root
    ci_committer: str
    chart_file: object  # compiled regex: group 1 is the chart name
    head_sha: str = ""  # when set, the pull request head and its last commit must be this commit

    def chart_yaml(self, chart):
        return f"{self.charts_path}/{chart}/Chart.yaml" if self.charts_path else f"{chart}/Chart.yaml"


def normalize_charts_path(raw):
    path = (raw or "").strip() or DEFAULT_CHARTS_PATH
    while path.startswith("./"):
        path = path[2:]
    path = path.strip("/")
    return "" if path in ("", ".") else path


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
    return Settings(base, charts_path, committer, chart_file, head_sha)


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
    old_m, new_m = SEMVER.match(str(old)), SEMVER.match(str(new))
    if not old_m or not new_m:
        raise NotRoutine(f"{where}: {old!r} -> {new!r} is not a plain X.Y.Z version")
    old_v = tuple(int(p) for p in old_m.groups())
    new_v = tuple(int(p) for p in new_m.groups())
    if new_v <= old_v:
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


def check_files(files, chart_file):
    """Returns the chart name; every file must be a modified Chart.yaml or values.yaml of one chart."""
    if not files:
        raise NotRoutine("pull request changes no files")
    charts = set()
    for f in files:
        m = chart_file.match(f["filename"])
        if not m:
            raise NotRoutine(f"{f['filename']} is outside Chart.yaml/values.yaml")
        if f["status"] != "modified":
            raise NotRoutine(f"{f['filename']} is {f['status']}, not modified")
        charts.add(m.group(1))
    if len(charts) != 1:
        raise NotRoutine(f"pull request touches several charts: {sorted(charts)}")
    return charts.pop()


def check_chart_yaml(base_text, head_text):
    base, head = yaml.safe_load(base_text) or {}, yaml.safe_load(head_text) or {}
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
        changes += 1
    return changes


def check_values_yaml(base_text, head_text, base_app, head_app):
    """base_app/head_app are the Chart.yaml appVersions: an empty image.tag means "use
    appVersion", so the bot pinning '' to the new appVersion is compared as that upgrade."""
    base, head = leaves(yaml.safe_load(base_text) or {}), leaves(yaml.safe_load(head_text) or {})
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
        changes += 1
    return changes


def classify(pr, files, commits, contents, settings=None):
    """pr carries base, title, body and (for the HEAD_SHA check) head, the head commit SHA.
    contents maps (path, "base"|"head") to the file text, and always holds the chart's
    Chart.yaml, changed or not. Returns (routine, reason, chart); the reason explains the
    verdict either way (main() writes it to the output only when not routine).

    settings defaults to load_settings() from the environment, so an unset CI_COMMITTER
    raises ConfigError instead of returning a verdict."""
    settings = settings or load_settings()
    chart = ""
    try:
        check_head(settings.head_sha, pr.get("head"), commits)
        check_metadata(pr, settings.base_branch)
        check_commits(commits, settings.ci_committer)
        chart = check_files(files, settings.chart_file)
        chart_yaml = settings.chart_yaml(chart)
        base_app = (yaml.safe_load(contents[(chart_yaml, "base")]) or {}).get("appVersion")
        head_app = (yaml.safe_load(contents[(chart_yaml, "head")]) or {}).get("appVersion")
        changes = 0
        for f in files:
            base, head = contents[(f["filename"], "base")], contents[(f["filename"], "head")]
            if f["filename"].endswith("/Chart.yaml"):
                changes += check_chart_yaml(base, head)
            else:
                changes += check_values_yaml(base, head, base_app, head_app)
        if changes == 0:
            raise NotRoutine("no version changed")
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
    pr = {"base": p["base"]["ref"], "head": p["head"]["sha"], "title": p["title"], "body": p["body"]}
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
    paths = {f["filename"] for f in files if f["status"] == "modified" and chart_file.match(f["filename"])}
    # The chart's Chart.yaml is read even when unchanged: its appVersion resolves empty image tags.
    paths |= {settings.chart_yaml(chart_file.match(path).group(1)) for path in paths}
    contents = {}
    for path in paths:
        for side, sha in (("base", p["base"]["sha"]), ("head", p["head"]["sha"])):
            contents[(path, side)] = gh_api(f"repos/{repo}/contents/{path}?ref={sha}", raw=True)

    routine, reason, chart = classify(pr, files, commits, contents, settings)
    reason = one_line(reason)
    print(f"routine={routine}: {reason}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.write(
                f"routine={'true' if routine else 'false'}\n"
                f"reason={'' if routine else reason}\n"
                f"chart={one_line(chart)}\n"
            )
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            verdict = "routine bump: merges when CI is green" if routine else "needs human review"
            out.write(f"### Chart bump classification\n\n**{verdict}**\n\n{reason}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
