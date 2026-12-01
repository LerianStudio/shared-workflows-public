#!/usr/bin/env python3
"""Run the shipped step against a chart tree on disk, a fake gh and real jq.

Usage: python3 src/config/changed-charts/test.py
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import unittest

HERE = Path(__file__).resolve().parent
ACTION = HERE / "action.yml"


def run_body(name):
    lines = ACTION.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {name}")
    start = next(i for i in range(start + 1, len(lines)) if lines[i].strip() == "run: |")
    body = []
    for line in lines[start + 1:]:
        if line.strip() and not line.startswith("        "):
            break
        body.append(line[8:])
    return "\n".join(body)


FAKE_GH = '''#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys
args = sys.argv[1:]
assert args[0] == "api", args
payload = json.loads(pathlib.Path(os.environ["FIXTURE_JSON"]).read_text())
query = args[args.index("--jq") + 1]
if args[1].endswith("/pulls/42"):
    total = os.environ.get("FIXTURE_TOTAL") or str(len(payload))
    payload = {"changed_files": int(total)}
else:
    assert args[1].endswith("/pulls/42/files"), args
result = subprocess.run(["jq", "-r", query], input=json.dumps(payload), text=True,
                        capture_output=True)
sys.stdout.write(result.stdout)
sys.stderr.write(result.stderr)
sys.exit(result.returncode)
'''

RENDER = ".github/configs/helm-render-values"
INSTALL = ".github/configs/helm-install-values"


def files(*names, renamed_from=None):
    out = [{"filename": n, "status": "modified"} for n in names]
    if renamed_from:
        out[-1]["previous_filename"] = renamed_from
        out[-1]["status"] = "renamed"
    return out


class ChangedChartsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for command in ("bash", "jq", "python3"):
            if not shutil.which(command):
                raise RuntimeError(f"required test command missing: {command}")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.chart("ledger", deps=["../common"])
        self.chart("console")
        self.chart("common", library=True)
        self.chart("plain", deps=["oci://ghcr.io/example"], oci=True)
        (self.repo / "charts/common/tests/basic").mkdir(parents=True)
        (self.repo / "charts/common/tests/basic/Chart.yaml").write_text("name: basic\n")

    def tearDown(self):
        self.tmp.cleanup()

    def chart(self, name, library=False, deps=(), oci=False):
        d = self.repo / "charts" / name
        d.mkdir(parents=True)
        body = f"apiVersion: v2\nname: {name}\nversion: 1.0.0\n"
        if library:
            body += "type: library\n"
        if deps:
            body += "dependencies:\n"
            for dep in deps:
                repo = dep if oci else f"file://{dep}"
                body += f"  - name: common\n    version: 1.0.0\n    repository: {repo}\n"
        (d / "Chart.yaml").write_text(body)

    def run_step(self, payload=None, charts="", values_dirs=f"{RENDER}\n{INSTALL}",
                 pr_event="42", self_path="", total="", charts_path="charts",
                 expect_failure=False):
        bindir = self.root / "bin"
        bindir.mkdir(exist_ok=True)
        gh = bindir / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o700)
        fixture = self.root / "fixture.json"
        fixture.write_text(json.dumps(payload or []))
        output = self.root / "output"
        output.write_text("")
        env = {
            "PATH": str(bindir) + os.pathsep + os.environ["PATH"],
            "GITHUB_OUTPUT": str(output),
            "GITHUB_ACTION_PATH": str(HERE),
            "RUNNER_TEMP": str(self.root),
            "GH_TOKEN": "fixture-token",
            "CHARTS_PATH": charts_path,
            "VALUES_DIRS": values_dirs,
            "REQUESTED": charts,
            "SELF_PATH": self_path,
            "PR_INPUT": "",
            "PR_EVENT": pr_event,
            "REPO": "example/charts",
            "FIXTURE_JSON": str(fixture),
            "FIXTURE_TOTAL": total,
        }
        done = subprocess.run(["bash", "-c", run_body("Resolve changed charts")], cwd=self.repo,
                              env=env, capture_output=True, text=True, timeout=30)
        log = done.stdout + done.stderr
        if expect_failure:
            self.assertNotEqual(done.returncode, 0, log)
            return log
        self.assertEqual(done.returncode, 0, log)
        values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        values["log"] = log
        return values

    # ---- ordinary scope ----

    def test_chart_file_puts_that_chart_in_scope(self):
        out = self.run_step(files("charts/console/values.yaml"))
        self.assertEqual(json.loads(out["charts"]), ["console"])
        self.assertEqual(out["charts-list"], "console")
        self.assertEqual(out["has-charts"], "true")

    def test_values_fixture_puts_its_chart_in_scope(self):
        out = self.run_step(files(f"{RENDER}/console.yaml", f"{INSTALL}/ledger.yml"))
        self.assertEqual(json.loads(out["charts"]), ["console", "ledger"])

    def test_dot_slash_paths_match_the_api_spelling(self):
        out = self.run_step(files("charts/console/values.yaml", f"{RENDER}/ledger.yaml"),
                            values_dirs=f"./{RENDER}/", charts_path="./charts/")
        self.assertEqual(json.loads(out["charts"]), ["console", "ledger"])

    def test_values_dir_outside_the_input_is_ignored(self):
        out = self.run_step(files(f"{RENDER}/console.yaml"), values_dirs="")
        self.assertEqual(out["has-charts"], "false")

    def test_chart_docs_are_out_of_scope(self):
        out = self.run_step(files("charts/console/README.md", "charts/console/CHANGELOG.md",
                                  "charts/console/docs/upgrade.md", "README.md"))
        self.assertEqual(out["has-charts"], "false")
        self.assertEqual(out["charts"], "[]")
        self.assertEqual(out["charts-list"], "")

    # ---- library and deletion indirection ----

    def test_library_is_replaced_by_its_local_consumers(self):
        out = self.run_step(files("charts/common/templates/_helpers.tpl"))
        self.assertEqual(json.loads(out["charts"]), ["ledger"])
        self.assertEqual(out["fixtures"], "charts/common/tests/basic")
        self.assertIn("a library chart", out["log"])

    def test_oci_consumer_of_the_library_is_not_scoped(self):
        out = self.run_step(files("charts/common/values.yaml"))
        self.assertNotIn("plain", json.loads(out["charts"]))

    def test_deleted_chart_scopes_its_local_consumers(self):
        shutil.rmtree(self.repo / "charts/common")
        out = self.run_step(files("charts/common/Chart.yaml"))
        self.assertEqual(json.loads(out["charts"]), ["ledger"])
        self.assertIn("is deleted", out["log"])

    def test_rename_counts_the_previous_path(self):
        out = self.run_step(files("charts/console-v2/Chart.yaml",
                                  renamed_from="charts/console/Chart.yaml"))
        self.assertEqual(json.loads(out["charts"]), ["console"])

    def test_self_path_warns(self):
        out = self.run_step(files(".github/workflows/gate.yml"),
                            self_path=".github/workflows/gate.yml")
        self.assertIn("::warning::", out["log"])
        self.assertEqual(out["has-charts"], "false")

    def test_mode_values_file_scopes_its_chart(self):
        out = self.run_step(files(f"{INSTALL}/console.ha.yaml"))
        self.assertEqual(json.loads(out["charts"]), ["console"])

    def test_chained_libraries_reach_their_apps(self):
        self.chart("libb", library=True)
        liba = self.repo / "charts/liba"
        liba.mkdir()
        (liba / "Chart.yaml").write_text(
            "apiVersion: v2\nname: liba\nversion: 1.0.0\ntype: library\n"
            "dependencies:\n  - name: libb\n    version: 1.0.0\n    repository: file://../libb\n")
        app = self.repo / "charts/app"
        app.mkdir()
        (app / "Chart.yaml").write_text(
            "apiVersion: v2\nname: app\nversion: 1.0.0\n"
            "dependencies:\n  - name: liba\n    version: 1.0.0\n    repository: file://../liba\n")
        out = self.run_step(files("charts/libb/templates/_x.tpl"))
        self.assertEqual(json.loads(out["charts"]), ["app"])

    def test_unsafe_discovered_name_fails(self):
        bad = self.repo / "charts" / "evil\ncharts=[]"
        bad.mkdir()
        (bad / "Chart.yaml").write_text(
            "apiVersion: v2\nname: evil\nversion: 1.0.0\n"
            "dependencies:\n  - name: common\n    version: 1.0.0\n    repository: file://../common\n")
        log = self.run_step(files("charts/common/values.yaml"), expect_failure=True)
        self.assertIn("Refusing chart names", log)

    def test_more_than_3000_files_fails_closed(self):
        log = self.run_step(files("charts/console/values.yaml"), total="3001", expect_failure=True)
        self.assertIn("at most 3000", log)

    # ---- explicit scope ----

    def test_requested_library_chart_fails(self):
        log = self.run_step(charts="common", expect_failure=True)
        self.assertIn("library chart", log)


    def test_requested_charts_skip_the_pull_request(self):
        out = self.run_step(charts="ledger console ledger", pr_event="")
        self.assertEqual(json.loads(out["charts"]), ["console", "ledger"])
        self.assertEqual(out["charts-list"], "console ledger")
        self.assertEqual(out["has-charts"], "true")
        self.assertEqual(out["fixtures"], "")

    def test_requested_chart_that_does_not_exist_fails(self):
        log = self.run_step(charts="nope", expect_failure=True)
        self.assertIn("No such chart: charts/nope", log)

    def test_requested_chart_with_a_path_fails(self):
        self.run_step(charts="../charts/console", expect_failure=True)

    def test_no_pull_request_and_no_charts_fails(self):
        log = self.run_step(pr_event="", expect_failure=True)
        self.assertIn("No pull request to read", log)


if __name__ == "__main__":
    unittest.main(verbosity=2)
