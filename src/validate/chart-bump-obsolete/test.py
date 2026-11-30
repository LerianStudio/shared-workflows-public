#!/usr/bin/env python3
"""Regression tests for obsolete.py, the rule that closes a bot bump the base branch moved past.

A false "obsolete" closes a bump nobody looked at, so every case that must keep the pull
request open is pinned here: a newer version, a value that is not SemVer, a path or chart
missing on the base tip, a change beyond the versions, a read error. The obsolete cases are
the two that were closed by hand: a bump to 3.1.1 left open while the base moved to 4.x, and
a bump to 1.1.1 while the base had been set to 1.2.0-beta.1.

    python3 src/validate/chart-bump-obsolete/test.py -v
"""

import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

_spec = importlib.util.spec_from_file_location(
    "chart_bump_obsolete", os.path.join(os.path.dirname(os.path.abspath(__file__)), "obsolete.py")
)
ob = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ob)

CHART = "charts/lender/Chart.yaml"
VALUES = "charts/lender/values.yaml"
FILES = [{"filename": CHART, "status": "modified"}, {"filename": VALUES, "status": "modified"}]


def chart_yaml(app, version="1.0.0", extra=""):
    return f'apiVersion: v2\nname: lender\nversion: {version}\nappVersion: "{app}"\n{extra}'


def values_yaml(tag, worker=None, extra=""):
    text = f'image:\n  repository: example/lender\n  tag: "{tag}"\n'
    if worker is not None:
        text += f'worker:\n  image:\n    repository: example/lender-worker\n    tag: "{worker}"\n'
    return text + extra


def contents(base, head, tip, files=FILES):
    """base/head/tip are (Chart.yaml text, values.yaml text); a None text is missing on that side."""
    out = {}
    for side, texts in ((ob.BASE, base), (ob.HEAD, head), (ob.TIP, tip)):
        out[(CHART, side)], out[(VALUES, side)] = texts
    return out


def decide(base, head, tip, files=FILES, base_branch="main", charts_path="charts"):
    return ob.decide(files, contents(base, head, tip, files), base_branch, charts_path)


class SemVer(unittest.TestCase):
    def order(self, *versions):
        keys = [ob.semver_key(v) for v in versions]
        self.assertNotIn(None, keys, versions)
        self.assertEqual(keys, sorted(keys), versions)
        self.assertEqual(len(set(keys)), len(keys), versions)

    def test_spec_precedence_example(self):
        # semver.org, item 11.
        self.order("1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-alpha.beta", "1.0.0-beta",
                   "1.0.0-beta.2", "1.0.0-beta.11", "1.0.0-rc.1", "1.0.0")

    def test_numeric_parts(self):
        self.order("1.9.0", "1.10.0", "1.10.1", "2.0.0", "10.0.0")

    def test_prerelease_below_release(self):
        self.order("1.1.1", "1.2.0-beta.1", "1.2.0")

    def test_leading_v_and_build_metadata(self):
        self.assertEqual(ob.semver_key("v1.2.3"), ob.semver_key("1.2.3"))
        self.assertEqual(ob.semver_key("1.2.3+build.5"), ob.semver_key("1.2.3"))

    def test_not_semver(self):
        for value in ("1.2", "1", "latest", "", "01.2.3", "1.2.3-", "1.2.3-01", "V1.2.3", "1.2.3.4", None, 1, 1.2):
            self.assertIsNone(ob.semver_key(value), value)


class Obsolete(unittest.TestCase):
    """Every proposed version is at or behind the base tip."""

    def assertObsolete(self, result):
        obsolete, reason, chart, versions = result
        self.assertTrue(obsolete, reason)
        self.assertEqual(chart, "lender")
        self.assertTrue(versions)
        return result

    def test_major_behind(self):
        # The lender case: a bump to 3.1.1 while main moved to 4.x.
        _, reason, _, versions = self.assertObsolete(decide(
            (chart_yaml("3.1.0"), values_yaml("3.1.0")),
            (chart_yaml("3.1.1"), values_yaml("3.1.1")),
            (chart_yaml("4.0.2"), values_yaml("4.0.2")),
        ))
        self.assertEqual(versions, [
            {"path": "Chart.yaml appVersion", "proposed": "3.1.1", "base": "4.0.2"},
            {"path": "values.yaml image.tag", "proposed": "3.1.1", "base": "4.0.2"},
        ])
        self.assertIn("main has 4.0.2", reason)

    def test_minor_behind(self):
        self.assertObsolete(decide(
            (chart_yaml("1.1.0"), values_yaml("1.1.0")),
            (chart_yaml("1.1.1"), values_yaml("1.1.1")),
            (chart_yaml("1.3.0"), values_yaml("1.3.0")),
        ))

    def test_equal(self):
        self.assertObsolete(decide(
            (chart_yaml("1.1.0"), values_yaml("1.1.0")),
            (chart_yaml("1.1.1"), values_yaml("1.1.1")),
            (chart_yaml("1.1.1"), values_yaml("1.1.1")),
        ))

    def test_release_behind_later_prerelease(self):
        # The 1.1.1 case: the base had been set to 1.2.0-beta.1 by hand.
        self.assertObsolete(decide(
            (chart_yaml("1.1.0"), values_yaml("1.1.0")),
            (chart_yaml("1.1.1"), values_yaml("1.1.1")),
            (chart_yaml("1.2.0-beta.1"), values_yaml("1.2.0-beta.1")),
        ))

    def test_prerelease_behind_its_release(self):
        self.assertObsolete(decide(
            (chart_yaml("1.1.0"), values_yaml("1.1.0")),
            (chart_yaml("1.2.0-rc.1"), values_yaml("1.2.0-rc.1")),
            (chart_yaml("1.2.0"), values_yaml("1.2.0")),
        ))

    def test_leading_v(self):
        self.assertObsolete(decide(
            (chart_yaml("1.1.0"), values_yaml("v1.1.0")),
            (chart_yaml("1.1.1"), values_yaml("v1.1.1")),
            (chart_yaml("1.2.0"), values_yaml("v1.2.0")),
        ))

    def test_values_only(self):
        files = [{"filename": VALUES, "status": "modified"}]
        self.assertObsolete(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0", worker="2.0.0")),
            (chart_yaml("1.0.0"), values_yaml("1.0.0", worker="2.0.1")),
            (chart_yaml("1.0.0"), values_yaml("1.0.0", worker="2.1.0")),
            files=files,
        ))

    def test_description_change_allowed(self):
        self.assertObsolete(decide(
            (chart_yaml("1.0.0", extra="description: old\n"), values_yaml("1.0.0")),
            (chart_yaml("1.0.1", extra="description: new\n"), values_yaml("1.0.1")),
            (chart_yaml("2.0.0", extra="description: new\n"), values_yaml("2.0.0")),
        ))

    def test_charts_at_repository_root(self):
        files = [{"filename": "lender/Chart.yaml", "status": "modified"}]
        c = {
            ("lender/Chart.yaml", ob.BASE): chart_yaml("1.0.0"),
            ("lender/Chart.yaml", ob.HEAD): chart_yaml("1.0.1"),
            ("lender/Chart.yaml", ob.TIP): chart_yaml("2.0.0"),
        }
        self.assertTrue(ob.decide(files, c, "main", "")[0])


class KeptOpen(unittest.TestCase):
    """Any doubt keeps the pull request open."""

    def assertKept(self, result, why):
        obsolete, reason, _, versions = result
        self.assertFalse(obsolete, reason)
        self.assertEqual(versions, [])
        self.assertIn(why, reason)

    def test_empty_tag_on_the_tip_is_kept(self):
        # Not every template reads an empty tag as appVersion, so the tip's version is unknown.
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("")),
            (chart_yaml("1.0.1"), values_yaml("1.0.1")),
            (chart_yaml("1.4.0"), values_yaml("")),
        ), "is empty")

    def test_empty_tag_on_the_head_is_kept(self):
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("1.0.1"), values_yaml("")),
            (chart_yaml("1.4.0"), values_yaml("1.4.0")),
        ), "is empty")

    def test_newer_than_tip(self):
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("1.1.0"), values_yaml("1.1.0")),
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
        ), "newer than 1.0.0 on main")

    def test_release_ahead_of_prerelease(self):
        self.assertKept(decide(
            (chart_yaml("1.1.0"), values_yaml("1.1.0")),
            (chart_yaml("1.2.0"), values_yaml("1.2.0")),
            (chart_yaml("1.2.0-beta.1"), values_yaml("1.2.0-beta.1")),
        ), "newer")

    def test_mixed_components(self):
        # The appVersion is behind the tip, the worker tag is ahead: not every version is obsolete.
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0", worker="2.0.0")),
            (chart_yaml("1.0.1"), values_yaml("1.0.1", worker="2.5.0")),
            (chart_yaml("1.2.0"), values_yaml("1.2.0", worker="2.1.0")),
        ), "worker.image.tag 2.5.0 is newer")

    def test_unparsable_proposed(self):
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("1.0.0"), values_yaml("latest")),
            (chart_yaml("2.0.0"), values_yaml("2.0.0")),
            files=[{"filename": VALUES, "status": "modified"}],
        ), "'latest' is not a SemVer version")

    def test_unparsable_on_tip(self):
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("1.0.1"), values_yaml("1.0.1")),
            (chart_yaml("1.2"), values_yaml("1.2")),
        ), "on main is '1.2', not a SemVer version")

    def test_path_missing_on_tip(self):
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0", worker="1.0.0")),
            (chart_yaml("1.0.0"), values_yaml("1.0.0", worker="1.0.1")),
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            files=[{"filename": VALUES, "status": "modified"}],
        ), "worker.image.tag is not on the base tip")

    def test_appversion_missing_on_tip(self):
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("1.0.1"), values_yaml("1.0.1")),
            ("apiVersion: v2\nname: lender\nversion: 1.0.0\n", values_yaml("2.0.0")),
        ), "appVersion is not on the base tip")

    def test_chart_missing_on_tip(self):
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("1.0.1"), values_yaml("1.0.1")),
            (None, None),
        ), "chart lender is not on the base tip")

    def test_values_missing_on_tip(self):
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("1.0.1"), values_yaml("1.0.1")),
            (chart_yaml("2.0.0"), None),
        ), "values.yaml is not on the base tip")

    def test_extra_file_changed(self):
        files = FILES + [{"filename": "charts/lender/README.md", "status": "modified"}]
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("1.0.1"), values_yaml("1.0.1")),
            (chart_yaml("2.0.0"), values_yaml("2.0.0")),
            files=files,
        ), "README.md is outside Chart.yaml/values.yaml")

    def test_added_file(self):
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("1.0.1"), values_yaml("1.0.1")),
            (chart_yaml("2.0.0"), values_yaml("2.0.0")),
            files=[{"filename": CHART, "status": "modified"}, {"filename": VALUES, "status": "added"}],
        ), "is added, not modified")

    def test_docs_pull_request_is_kept(self):
        # A bot docs pull request (an upgrade guide) proposes no version: the sweep lists only
        # branch_prefix pull requests, and this rule would keep one anyway.
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("2.0.0"), values_yaml("2.0.0")),
            files=[{"filename": "charts/lender/docs/UPGRADE-2.0.md", "status": "added"}],
        ), "UPGRADE-2.0.md is outside Chart.yaml/values.yaml")

    def test_values_change_beyond_tags(self):
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0", extra="replicaCount: 1\n")),
            (chart_yaml("1.0.1"), values_yaml("1.0.1", extra="replicaCount: 2\n")),
            (chart_yaml("2.0.0"), values_yaml("2.0.0", extra="replicaCount: 1\n")),
        ), "replicaCount, which is not an image tag")

    def test_values_adds_key(self):
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("1.0.1"), values_yaml("1.0.1", extra="configmap:\n  NEW_VAR: x\n")),
            (chart_yaml("2.0.0"), values_yaml("2.0.0")),
        ), "adds or removes keys")

    def test_chart_version_change(self):
        self.assertKept(decide(
            (chart_yaml("1.0.0", version="1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("1.0.1", version="1.0.1"), values_yaml("1.0.1")),
            (chart_yaml("2.0.0"), values_yaml("2.0.0")),
        ), "more than appVersion/description")

    def test_no_version_proposed(self):
        self.assertKept(decide(
            (chart_yaml("1.0.0", extra="description: a\n"), values_yaml("1.0.0")),
            (chart_yaml("1.0.0", extra="description: b\n"), values_yaml("1.0.0")),
            (chart_yaml("2.0.0"), values_yaml("2.0.0")),
            files=[{"filename": CHART, "status": "modified"}],
        ), "proposes no version")

    def test_ambiguous_yaml_on_tip(self):
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("1.0.1"), values_yaml("1.0.1")),
            (chart_yaml("2.0.0"), values_yaml("2.0.0", extra="a: 1\na: 2\n")),
        ), "duplicate key")

    def test_unparsable_yaml(self):
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("1.0.1"), values_yaml("1.0.1")),
            (chart_yaml("2.0.0"), "image: [unclosed\n"),
        ), "does not parse")

    def test_two_charts(self):
        files = FILES + [{"filename": "charts/other/values.yaml", "status": "modified"}]
        self.assertKept(decide(
            (chart_yaml("1.0.0"), values_yaml("1.0.0")),
            (chart_yaml("1.0.1"), values_yaml("1.0.1")),
            (chart_yaml("2.0.0"), values_yaml("2.0.0")),
            files=files,
        ), "several charts")


class FakeApi:
    """gh_api stand-in: answers from a dict of path -> text; NotFound or an error otherwise."""

    def __init__(self, answers, missing=(), fail=()):
        self.answers, self.missing, self.fail, self.calls = answers, set(missing), set(fail), []

    def __call__(self, path, raw=False, paginate=False):
        self.calls.append(path)
        if path in self.fail:
            raise RuntimeError(f"gh api {path} failed: HTTP 502")
        if path in self.missing:
            raise ob.NotFound(path)
        return self.answers[path]


REPO = "acme/charts"
HEAD_SHA, TIP_SHA, MB_SHA = "h" * 40, "t" * 40, "m" * 40


def api_answers(state="open", base="main", tip_chart=None, tip_values=None):
    answers = {
        f"repos/{REPO}/pulls/7": json.dumps({"state": state, "head": {"sha": HEAD_SHA}, "base": {"ref": base}}),
        f"repos/{REPO}/git/ref/heads/main": json.dumps({"object": {"sha": TIP_SHA}}),
        f"repos/{REPO}/compare/{TIP_SHA}...{HEAD_SHA}": json.dumps({"merge_base_commit": {"sha": MB_SHA}}),
        f"repos/{REPO}/pulls/7/files": json.dumps([FILES]),
    }
    for sha, app in ((MB_SHA, "3.1.0"), (HEAD_SHA, "3.1.1"), (TIP_SHA, "4.0.2")):
        answers[f"repos/{REPO}/contents/{CHART}?ref={sha}"] = chart_yaml(app)
        answers[f"repos/{REPO}/contents/{VALUES}?ref={sha}"] = values_yaml(app)
    if tip_chart is not None:
        answers[f"repos/{REPO}/contents/{CHART}?ref={TIP_SHA}"] = tip_chart
    if tip_values is not None:
        answers[f"repos/{REPO}/contents/{VALUES}?ref={TIP_SHA}"] = tip_values
    return answers


class Main(unittest.TestCase):
    def run_main(self, api, pr="7"):
        with tempfile.NamedTemporaryFile("r", delete=False) as out:
            env = {"GITHUB_REPOSITORY": REPO, "PR_NUMBER": pr, "GITHUB_OUTPUT": out.name}
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(ob, "gh_api", api), \
                    redirect_stdout(stdout), redirect_stderr(stderr):
                code = ob.main()
            with open(out.name, encoding="utf-8") as written:
                outputs = dict(line.split("=", 1) for line in written.read().splitlines())
        os.unlink(out.name)
        return code, outputs, stdout.getvalue() + stderr.getvalue()

    def test_obsolete_outputs(self):
        code, outputs, _ = self.run_main(FakeApi(api_answers()))
        self.assertEqual(code, 0)
        self.assertEqual(outputs["obsolete"], "true")
        self.assertEqual(outputs["chart"], "lender")
        self.assertEqual(outputs["head-sha"], HEAD_SHA)
        self.assertEqual(json.loads(outputs["versions"])[0], {"path": "Chart.yaml appVersion", "proposed": "3.1.1", "base": "4.0.2"})

    def test_compares_with_merge_base_and_tip(self):
        api = FakeApi(api_answers())
        self.run_main(api)
        self.assertIn(f"repos/{REPO}/contents/{VALUES}?ref={MB_SHA}", api.calls)
        self.assertIn(f"repos/{REPO}/contents/{VALUES}?ref={TIP_SHA}", api.calls)

    def test_newer_outputs(self):
        code, outputs, _ = self.run_main(FakeApi(api_answers(tip_chart=chart_yaml("3.1.0"), tip_values=values_yaml("3.1.0"))))
        self.assertEqual(code, 0)
        self.assertEqual(outputs["obsolete"], "false")
        self.assertEqual(outputs["versions"], "[]")

    def test_read_failure_keeps_open(self):
        api = FakeApi(api_answers(), fail={f"repos/{REPO}/contents/{VALUES}?ref={TIP_SHA}"})
        code, outputs, log = self.run_main(api)
        self.assertEqual(code, 0)
        self.assertEqual(outputs["obsolete"], "false")
        self.assertIn("could not be judged", outputs["reason"])
        self.assertIn("::warning::", log)

    def test_head_file_missing_keeps_open(self):
        api = FakeApi(api_answers(), missing={f"repos/{REPO}/contents/{VALUES}?ref={HEAD_SHA}"})
        code, outputs, _ = self.run_main(api)
        self.assertEqual(code, 0)
        self.assertEqual(outputs["obsolete"], "false")

    def test_chart_missing_on_tip(self):
        api = FakeApi(api_answers(), missing={
            f"repos/{REPO}/contents/{CHART}?ref={TIP_SHA}", f"repos/{REPO}/contents/{VALUES}?ref={TIP_SHA}"})
        code, outputs, _ = self.run_main(api)
        self.assertEqual(outputs["obsolete"], "false")
        self.assertIn("not on the base tip", outputs["reason"])

    def test_closed_pull_request(self):
        code, outputs, _ = self.run_main(FakeApi(api_answers(state="closed")))
        self.assertEqual(outputs["obsolete"], "false")
        self.assertIn("pull request is closed", outputs["reason"])

    def test_other_base(self):
        code, outputs, _ = self.run_main(FakeApi(api_answers(base="release/1.x")))
        self.assertEqual(outputs["obsolete"], "false")
        self.assertIn("not main", outputs["reason"])

    def test_invalid_pr_number_fails(self):
        code, _, log = self.run_main(FakeApi({}), pr="7; rm -rf /")
        self.assertEqual(code, 1)
        self.assertIn("::error::", log)

    def test_branch_name_is_quoted(self):
        self.assertEqual(ob.q("release/1.x#y"), "release/1.x%23y")


if __name__ == "__main__":
    unittest.main()
