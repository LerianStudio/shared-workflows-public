#!/usr/bin/env python3
"""Decide whether an open bot chart bump was made obsolete by a later change on its base branch.

chart-bump-classify judges a bump against the commit it was opened from, so a bump left open
while the base branch moved past it (a newer bump merged, a version set by hand) still looks
like an upgrade. This script compares what the bump proposes with the CURRENT tip of the base
branch instead. The rule fails closed: the bump is obsolete only when every condition holds,
and anything unexpected keeps it open.

    - the pull request is open and targets BASE_BRANCH;
    - only <CHARTS_PATH>/<chart>/Chart.yaml and <CHARTS_PATH>/<chart>/values.yaml of one chart
      are modified (the bump shape), and every file read is one Helm and PyYAML read alike
      (chart-bump-classify's strict loader);
    - against the merge base, Chart.yaml changes only appVersion and description, and
      values.yaml changes only leaves ending in image.tag, none added or removed;
    - every version the bump proposes (a changed appVersion, every changed image.tag; an empty
      tag stands for the chart's appVersion, on either side) exists at the same path on the base
      tip, both values are SemVer 2.0 (a leading `v` allowed), and the proposed one is lower
      than or equal to the tip's by SemVer precedence (a pre-release is lower than its release).

A version that is not SemVer, a path or chart missing on the tip, a pull request that proposes
no version, or any read error keeps the pull request open (obsolete=false).

Environment:
    GITHUB_REPOSITORY   owner/repo the pull request belongs to
    PR_NUMBER           pull request to judge
    BASE_BRANCH         branch whose current tip the bump is compared with (default: main)
    CHARTS_PATH         directory holding <chart>/Chart.yaml and <chart>/values.yaml
                        (default: charts; `.` for charts at the repository root)

Calls `gh api` (GH_TOKEN) and writes obsolete, reason, chart, head-sha and versions to
GITHUB_OUTPUT. Only an invalid PR_NUMBER fails the step; a read error is a verdict
(obsolete=false), so one unreadable bump never stops a sweep over the others.
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
import urllib.parse

# The whole repository is downloaded at the composite's ref, so the sibling composite is there.
# Its strict YAML loader, leaf walk and file-shape check are reused rather than copied: the two
# composites must read a chart file the same way.
_CLASSIFY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "chart-bump-classify", "classify.py")
_spec = importlib.util.spec_from_file_location("chart_bump_classify", _CLASSIFY)
cbc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cbc)
yaml = cbc.yaml

# SemVer 2.0 (semver.org), with an optional leading `v`.
_IDENT = r"(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
SEMVER = re.compile(
    rf"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    rf"(?:-({_IDENT}(?:\.{_IDENT})*))?"
    r"(?:\+[0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*)?$"
)

DEFAULT_BASE_BRANCH = "main"
TIP = "tip"  # contents side: the base branch's current tip
BASE = "base"  # contents side: the merge base of the pull request
HEAD = "head"  # contents side: the pull request head


class Keep(Exception):
    """The pull request stays open; the message says why."""


def semver_key(value):
    """The SemVer 2.0 precedence key of value, or None when it is not a SemVer string.
    Build metadata is ignored; a release sorts above its pre-releases; pre-release
    identifiers compare numerically when numeric, lexically otherwise, numeric first."""
    if not isinstance(value, str):
        return None
    m = SEMVER.match(value)
    if not m:
        return None
    major, minor, patch, pre = m.groups()
    if pre is None:
        return (int(major), int(minor), int(patch), 1, ())
    ids = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split("."))
    return (int(major), int(minor), int(patch), 0, ids)


def load(text, name):
    """A mapping read with chart-bump-classify's strict loader; anything else keeps the PR open."""
    try:
        document = cbc.load_yaml(text, name)
    except cbc.NotRoutine as e:
        raise Keep(str(e)) from None
    except yaml.YAMLError as e:
        raise Keep(f"{name} does not parse: {cbc.one_line(e)}") from None
    if not isinstance(document, dict):
        raise Keep(f"{name} is not a mapping")
    return document


def effective(tag, app_version):
    """An empty image tag stands for the chart's appVersion."""
    return app_version if tag in ("", None) else tag


def rest(chart):
    """Chart.yaml without the keys a bump may change."""
    return {k: v for k, v in chart.items() if k not in ("appVersion", "description")}


def chart_file_pattern(charts_path):
    prefix = re.escape(charts_path) + "/" if charts_path else ""
    return re.compile(rf"^{prefix}([^/]+)/(Chart|values)\.yaml$")


def chart_yaml_path(charts_path, chart):
    return f"{charts_path}/{chart}/Chart.yaml" if charts_path else f"{chart}/Chart.yaml"


def proposals(files, contents, charts_path):
    """(chart, [(where, proposed, on_tip)]) for every version the pull request proposes.
    contents maps (path, BASE|HEAD|TIP) to the file text; a TIP text of None is a file missing
    on the base tip. Raises Keep for any shape this rule does not judge."""
    try:
        chart = cbc.check_files(files, chart_file_pattern(charts_path))
    except cbc.NotRoutine as e:
        raise Keep(str(e)) from None
    chart_yaml = chart_yaml_path(charts_path, chart)
    if contents[(chart_yaml, TIP)] is None:
        raise Keep(f"chart {chart} is not on the base tip")
    charts = {side: load(contents[(chart_yaml, side)], "Chart.yaml") for side in (BASE, HEAD, TIP)}
    app = {side: doc.get("appVersion") for side, doc in charts.items()}

    found = []
    for f in sorted(files, key=lambda f: f["filename"]):
        path = f["filename"]
        if path.endswith("/Chart.yaml"):
            if not cbc.same(rest(charts[BASE]), rest(charts[HEAD])):
                raise Keep("Chart.yaml changes more than appVersion/description")
            if not cbc.same(app[BASE], app[HEAD]):
                if "appVersion" not in charts[TIP]:
                    raise Keep("Chart.yaml appVersion is not on the base tip")
                found.append(("Chart.yaml appVersion", app[HEAD], app[TIP]))
            continue
        if contents[(path, TIP)] is None:
            raise Keep(f"{path} is not on the base tip")
        base, head = leaves(contents[(path, BASE)]), leaves(contents[(path, HEAD)])
        tip = leaves(contents[(path, TIP)])
        if set(base) != set(head):
            raise Keep("values.yaml adds or removes keys")
        for leaf in sorted(base):
            if cbc.same(base[leaf], head[leaf]):
                continue
            dotted = cbc.render(leaf)
            if leaf[-2:] != cbc.IMAGE_TAG:
                raise Keep(f"values.yaml changes {dotted}, which is not an image tag")
            if leaf not in tip:
                raise Keep(f"values.yaml {dotted} is not on the base tip")
            # Not every template reads an empty tag as appVersion (a migrations image may follow
            # another component), so an empty tag on either side cannot be compared.
            if tip[leaf] in ("", None) or head[leaf] in ("", None):
                raise Keep(f"values.yaml {dotted} is empty, so the version it deploys is not known")
            found.append((f"values.yaml {dotted}", effective(head[leaf], app[HEAD]), effective(tip[leaf], app[TIP])))
    return chart, found


def leaves(text):
    return cbc.leaves(load(text, "values.yaml"))


def decide(files, contents, base_branch, charts_path):
    """Returns (obsolete, reason, chart, versions). versions lists {path, proposed, base} for an
    obsolete bump and is empty otherwise."""
    chart = ""
    try:
        chart, found = proposals(files, contents, charts_path)
        if not found:
            raise Keep("proposes no version")
        for where, proposed, on_tip in found:
            new, old = semver_key(proposed), semver_key(on_tip)
            if new is None:
                raise Keep(f"{where} {proposed!r} is not a SemVer version")
            if old is None:
                raise Keep(f"{where} on {base_branch} is {on_tip!r}, not a SemVer version")
            if new > old:
                raise Keep(f"{where} {proposed} is newer than {on_tip} on {base_branch}")
    except Keep as e:
        return False, str(e), chart, []
    versions = [{"path": where, "proposed": str(p), "base": str(t)} for where, p, t in found]
    listed = "; ".join(f"{v['path']} {v['proposed']} ({base_branch} has {v['base']})" for v in versions)
    return True, f"every version this bump of {chart} proposes is already at or behind {base_branch}: {listed}", chart, versions


class NotFound(Exception):
    pass


def gh_api(path, raw=False, paginate=False):
    cmd = ["gh", "api", path]
    if raw:
        cmd += ["-H", "Accept: application/vnd.github.raw"]
    if paginate:
        cmd += ["--paginate", "--slurp"]
    run = subprocess.run(cmd, capture_output=True, text=True)
    if run.returncode != 0:
        if "HTTP 404" in run.stderr:
            raise NotFound(path)
        raise RuntimeError(f"gh api {path} failed: {cbc.one_line(run.stderr)[:300]}")
    return run.stdout


def q(text):
    return urllib.parse.quote(text, safe="/")


def read(repo, number, base_branch, charts_path):
    """Reads the pull request and its chart files at the merge base, the head and the base tip.
    Returns (head_sha, files, contents); raises Keep for a pull request this rule does not judge."""
    p = json.loads(gh_api(f"repos/{repo}/pulls/{number}"))
    head_sha = p["head"]["sha"]
    if p["state"] != "open":
        raise Keep(f"pull request is {p['state']}")
    if p["base"]["ref"] != base_branch:
        raise Keep(f"base branch is {p['base']['ref']}, not {base_branch}")
    tip_sha = json.loads(gh_api(f"repos/{repo}/git/ref/heads/{q(base_branch)}"))["object"]["sha"]
    merge_base = json.loads(gh_api(f"repos/{repo}/compare/{tip_sha}...{head_sha}"))["merge_base_commit"]["sha"]
    files = [f for page in json.loads(gh_api(f"repos/{repo}/pulls/{number}/files", paginate=True)) for f in page]
    pattern = chart_file_pattern(charts_path)
    paths = {f["filename"] for f in files if f["status"] == "modified" and pattern.match(f["filename"])}
    # The chart's Chart.yaml is read even when unchanged: its appVersion resolves empty image tags.
    paths |= {chart_yaml_path(charts_path, pattern.match(path).group(1)) for path in paths}
    contents = {}
    for path in paths:
        for side, sha in ((BASE, merge_base), (HEAD, head_sha), (TIP, tip_sha)):
            try:
                contents[(path, side)] = gh_api(f"repos/{repo}/contents/{q(path)}?ref={sha}", raw=True)
            except NotFound:
                if side != TIP:
                    raise
                contents[(path, side)] = None
    return head_sha, files, contents


def main():
    repo, number = os.environ["GITHUB_REPOSITORY"], os.environ.get("PR_NUMBER", "")
    if not re.fullmatch(r"[1-9][0-9]*", number):
        sys.stderr.write(f"::error::PR_NUMBER {number!r} is not a pull request number\n")
        return 1
    base_branch = (os.environ.get("BASE_BRANCH") or "").strip() or DEFAULT_BASE_BRANCH
    charts_path = cbc.normalize_charts_path(os.environ.get("CHARTS_PATH"))

    head_sha, chart, versions = "", "", []
    try:
        head_sha, files, contents = read(repo, number, base_branch, charts_path)
        obsolete, reason, chart, versions = decide(files, contents, base_branch, charts_path)
    except Keep as e:
        obsolete, reason = False, str(e)
    except Exception as e:  # noqa: BLE001 - fail closed: any read error keeps the bump open
        obsolete, reason = False, f"could not be judged ({type(e).__name__}: {e}); kept open"
        print(f"::warning::#{number} {cbc.one_line(reason)}")

    reason = cbc.one_line(reason)
    print(f"#{number} obsolete={'true' if obsolete else 'false'}: {reason}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.write(
                f"obsolete={'true' if obsolete else 'false'}\n"
                f"reason={reason}\n"
                f"chart={cbc.one_line(chart)}\n"
                f"head-sha={head_sha}\n"
                f"versions={json.dumps(versions, separators=(',', ':'))}\n"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
