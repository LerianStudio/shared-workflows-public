#!/usr/bin/env python3
"""Resolve which Helm charts a pull request touches.

Usage: changed_charts.py <changed-files>

<changed-files> holds one path per line, taken from the pull request's own file
list (the composite fills it from the API, never from a local diff). The result
goes to $GITHUB_OUTPUT, or to stdout when it is unset:

  charts       JSON array, for a job matrix
  charts-list  the same names, space-separated, for a shell loop
  has-charts   true when the list is not empty
  fixtures     space-separated test fixture charts of a changed library
               (<charts-path>/<lib>/tests/*/Chart.yaml)

A pull request is scoped to the charts it changed, never to the repository.
These paths put a chart in scope:

  <charts-path>/<name>/**        that chart
  <values-dir>/<name>[.<mode>].yaml
                                 that chart (its values, or a mode variant's),
                                 for every directory in VALUES_DIRS

A chart's README, CHANGELOG and docs/ are left out: they never reach a rendered
manifest.

A changed library chart is the one indirection. It has no images and cannot be
installed, so it is replaced by the charts that consume it from the working
tree through a file:// dependency, and only those, followed through chained
libraries until an installable chart is reached. A chart pinning the library
from a registry receives the published version whatever the working tree says,
and comes into scope by the ordinary rule when its dependency is bumped.

Environment:
  CHARTS_PATH   directory holding the charts (default: charts)
  VALUES_DIRS   newline-separated directories of per-chart values files
  SELF_PATH     a path whose change warns instead of widening the scope
"""

import json
import os
import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - depends on the runner image
    print("::error::changed-charts needs PyYAML (python3-yaml) on the runner")
    sys.exit(1)


SAFE_NAME = re.compile(r"\A[A-Za-z0-9._-]+\Z")
SAFE_PATH = re.compile(r"\A[A-Za-z0-9._/-]+\Z")


def load(path):
    try:
        return yaml.safe_load(path.read_text()) or {}
    except Exception:
        return {}


def repo_path(path):
    """`./charts/` and `charts` name the same directory; the API spells it `charts/...`."""
    path = path.strip()
    while path.startswith("./"):
        path = path[2:]
    return path.strip("/")


class Scope:
    def __init__(self, charts_path, values_dirs):
        charts_path = repo_path(charts_path) or "charts"
        self.charts = Path(charts_path)
        prefix = re.escape(charts_path)
        self.chart_path = re.compile(rf"^{prefix}/([^/]+)/")
        self.chart_docs = re.compile(
            rf"^{prefix}/[^/]+/(?:README(?:\.params)?\.md|CHANGELOG\.md|docs/.*)$"
        )
        self.values = [
            re.compile(rf"^{re.escape(repo_path(d))}/([^/.]+)(?:\.[^/]+)?\.ya?ml$")
            for d in values_dirs
            if repo_path(d)
        ]

    def is_library(self, name):
        chart = load(self.charts / name / "Chart.yaml")
        return str(chart.get("type", "")).lower() == "library"

    def local_dependents(self, library_dir):
        """Charts consuming `library_dir` from the working tree.

        Matched on the resolved file:// path, not on the declared dependency
        name: a rename changes the name, and consumers still carrying the old
        one would make the library look unused.
        """
        target = (self.charts / library_dir).resolve()
        out = set()
        for chart_yaml in sorted(self.charts.glob("*/Chart.yaml")):
            consumer = chart_yaml.parent
            for dep in load(chart_yaml).get("dependencies") or []:
                repo = str(dep.get("repository", ""))
                if not repo.startswith("file://"):
                    continue
                try:
                    resolved = (consumer / repo[len("file://"):]).resolve()
                except (OSError, ValueError):
                    continue
                if resolved == target:
                    out.add(consumer.name)
        return out

    def resolve(self, changed):
        scope = set()
        for path in changed:
            if self.chart_docs.match(path):
                continue
            for pattern in [self.chart_path, *self.values]:
                m = pattern.match(path)
                if m:
                    scope.add(m.group(1))

        # Anything in scope that is not an installable chart is asked what
        # depends on it: a library, and a chart the pull request DELETED, whose
        # file:// consumers are the ones most certainly broken.
        # A worklist, not a pass over a snapshot: a library added as the
        # consumer of another library must itself be expanded, or the apps at
        # the end of the chain never come into scope.
        notices = []
        fixtures = []
        pending = sorted(scope)
        seen = set()
        while pending:
            name = pending.pop(0)
            if name in seen:
                continue
            seen.add(name)
            gone = not (self.charts / name / "Chart.yaml").exists()
            if gone or self.is_library(name):
                fixtures += sorted(
                    str(p.parent) for p in (self.charts / name / "tests").glob("*/Chart.yaml")
                )
                deps = self.local_dependents(name)
                if not deps:
                    continue
                kind = "deleted" if gone else "a library chart"
                notices.append(
                    f"{name} is {kind}: scoping to its {len(deps)} local "
                    f"dependent(s) ({', '.join(sorted(deps))})"
                )
                scope.update(deps)
                pending.extend(sorted(deps - seen))

        # Existence before the library test: a pull request can delete
        # Chart.yaml and leave the directory, which must drop out, not raise.
        final = sorted(
            name
            for name in scope
            if (self.charts / name / "Chart.yaml").exists() and not self.is_library(name)
        )
        return final, fixtures, notices


def main(argv):
    if len(argv) != 2:
        print("usage: changed_charts.py <changed-files>", file=sys.stderr)
        return 2

    changed = [line.strip() for line in Path(argv[1]).read_text().splitlines() if line.strip()]

    self_path = os.environ.get("SELF_PATH", "")
    if self_path and self_path in changed:
        print(
            f"::warning::This pull request changes {self_path} itself. No chart is "
            "verified by it; review the logic by hand."
        )

    scope = Scope(
        os.environ.get("CHARTS_PATH", "") or "charts",
        os.environ.get("VALUES_DIRS", "").splitlines(),
    )
    final, fixtures, notices = scope.resolve(changed)
    for n in notices:
        print(f"::notice::{n}")

    # Names come from the pull request and the working tree, and each lands on
    # its own GITHUB_OUTPUT line: a name holding a newline or a shell
    # metacharacter would forge another output or reach a caller's script.
    bad = [n for n in final if not SAFE_NAME.match(n)]
    bad += [f for f in fixtures if not SAFE_PATH.match(f)]
    if bad:
        print(f"::error::Refusing chart names outside [A-Za-z0-9._-]: {bad!r}")
        return 1

    if final:
        print(f"::notice::Charts in scope: {' '.join(final)}")
    else:
        print("::notice::No installable chart changed by this pull request")
    # Two shapes of the same list: `charts` feeds a job matrix, `charts-list`
    # a shell loop, so no caller needs its own jq.
    result = (
        f"fixtures={' '.join(fixtures)}\n"
        f"charts={json.dumps(final)}\n"
        f"charts-list={' '.join(final)}\n"
        f"has-charts={'true' if final else 'false'}\n"
    )
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            out.write(result)
    else:
        sys.stdout.write(result)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
