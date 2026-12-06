#!/usr/bin/env python3
"""Offline regression tests: python3 test-tooling.py (requires PyYAML and Helm).

Execute the actual composite's isolation step, then real Helm commands against
an intentionally contaminated HOME. No downloads, cluster, or plugin installs.
Set HELM_BIN to exercise another installed Helm version.

The ArgoCD tests run the sync step's own shell functions against a stub CLI.
"""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml


ACTION = Path(__file__).with_name("action.yml")
STEPS = yaml.safe_load(ACTION.read_text())["runs"]["steps"]
HELM = shutil.which(os.environ.get("HELM_BIN", "helm"))


class HelmToolingTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(HELM, "Install Helm or set HELM_BIN before running tests")
        self.temp = tempfile.TemporaryDirectory(prefix="gitops-chart-tooling-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.plugins = self.home / ".local/share/helm/plugins"
        for name in ("diff", "helm-diff-linux-amd64"):
            plugin = self.plugins / name
            plugin.mkdir(parents=True)
            (plugin / "plugin.yaml").write_text(
                'name: diff\nversion: "1.0.0"\nusage: fixture\n'
                'description: duplicate-name fixture\ncommand: /bin/true\n'
            )
        self.before = {str(p.relative_to(self.home)): p.read_bytes()
                       for p in self.home.rglob("*") if p.is_file()}
        self.runner_temp = self.root / "runner temp"
        self.runner_temp.mkdir()
        self.env_file = self.root / "github-env"
        self.env_file.touch()
        # Never inspect or modify the host's real Helm/plugin/registry state.
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("HELM_", "XDG_"))}
        self.env.update(HOME=str(self.home), RUNNER_TEMP=str(self.runner_temp),
                        GITHUB_ENV=str(self.env_file),
                        HELM_PLUGINS=str(self.plugins))

    def helm(self, *args, env=None):
        if HELM is None:
            self.fail("Install Helm or set HELM_BIN before running tests")
        return subprocess.run([HELM, *args], env=env or self.env,
                              text=True, capture_output=True, check=False)

    def isolate(self):
        step = next((s for s in STEPS
                     if s.get("name") == "Isolate Helm plugins"), None)
        if step is None:
            self.fail("Missing isolation before Helm setup")
        setup = next(s for s in STEPS if s.get("name") == "Set up helmfile")
        self.assertLess(STEPS.index(step), STEPS.index(setup))
        result = subprocess.run(["bash", "--noprofile", "--norc", "-e",
                                 "-o", "pipefail", "-c", step["run"]],
                                env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        # Model the runner's GITHUB_ENV loading for ALL subsequent steps.
        exported = dict(line.split("=", 1)
                        for line in self.env_file.read_text().splitlines())
        self.assertIn("HELM_PLUGINS", exported)
        directory = Path(exported["HELM_PLUGINS"])
        self.assertTrue(directory.is_dir())
        self.assertEqual(directory.parent, self.runner_temp)
        return {**self.env, **exported}

    def test_fixture_reproduces_duplicate_plugin_failure(self):
        result = self.helm("plugin", "list")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('two plugins claim the name "diff"', result.stderr)

    def test_existing_duplicates_are_ignored_without_deleting_them(self):
        isolated = self.isolate()
        result = self.helm("plugin", "list", env=isolated)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("diff", result.stdout)
        after = {str(p.relative_to(self.home)): p.read_bytes()
                 for p in self.home.rglob("*") if p.is_file()}
        self.assertEqual(self.before, after)

    def test_each_invocation_gets_a_fresh_empty_directory(self):
        first = self.isolate()["HELM_PLUGINS"]
        (Path(first) / "previous-invocation").touch()
        second = self.isolate()["HELM_PLUGINS"]
        self.assertNotEqual(first, second)
        self.assertEqual(list(Path(second).iterdir()), [])
        self.assertTrue((Path(first) / "previous-invocation").is_file())

    def test_isolation_failure_does_not_fall_back_to_shared_plugins(self):
        step = next(s for s in STEPS if s.get("name") == "Isolate Helm plugins")
        broken = {**self.env, "RUNNER_TEMP": str(self.root / "missing")}
        result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", step["run"]],
                                env=broken, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.env_file.read_text(), "")
        self.assertFalse(step.get("continue-on-error", False))

    def test_isolated_helm_renders_and_still_rejects_invalid_charts(self):
        isolated = self.isolate()
        chart = self.root / "chart"
        (chart / "templates").mkdir(parents=True)
        (chart / "Chart.yaml").write_text(
            "apiVersion: v2\nname: fixture\nversion: 0.1.0\n")
        template = chart / "templates/configmap.yaml"
        template.write_text("apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: fixture\n")
        for command in ("lint", "template"):
            result = self.helm(command, str(chart), env=isolated)
            self.assertEqual(result.returncode, 0, result.stderr)
        template.write_text('{{ fail "render must fail closed" }}\n')
        result = self.helm("template", str(chart), env=isolated)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("render must fail closed", result.stderr)
        gate = next(s for s in STEPS if s.get("name") == "Render every changed helmfile")
        self.assertFalse(gate.get("continue-on-error", False))
        self.assertIn("set -euo pipefail", gate["run"])
        self.assertIn('helmfile --file "$helmfile_path" lint', gate["run"])
        self.assertIn('helmfile --file "$helmfile_path" template', gate["run"])


class ArgoWaitRetryTests(unittest.TestCase):
    """sync_and_wait from the sync step, against a stub argocd CLI.

    Call N of `app wait --health` reads the response file waits/N: `ok` exits 0,
    any other text is printed as the CLI's output (its last line last) and exits 1.
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="gitops-argo-wait-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        step = next(s for s in STEPS
                    if s.get("name") == "Sync the affected ArgoCD applications")
        run = step["run"]
        start = run.index("\nargo() {") + 1
        end = run.index("\n# environments/<cluster>")
        functions = run[start:end].replace("/tmp/argocd", str(self.root / "argocd"))
        stub = self.root / "argocd"
        stub.write_text(
            "#!/usr/bin/env bash\n"
            "case \"$2\" in\n"
            "  get) exit 1 ;;\n"
            "  sync) exit 0 ;;\n"
            "esac\n"
            f"echo x >> {self.root}/calls\n"
            f"n=$(wc -l < {self.root}/calls)\n"
            f"r=$(cat {self.root}/waits/$n)\n"
            "[ \"$r\" = ok ] && exit 0\n"
            "printf '%s\\n' \"$r\"; exit 1\n")
        stub.chmod(0o755)
        self.script = ("set -euo pipefail\nARGOCD_URL=u ARGOCD_TOKEN=t SYNC_TIMEOUT=5\n"
                       + functions + "sleep() { :; }\nsync_and_wait app\n")

    def wait(self, *readings):
        waits = self.root / "waits"
        shutil.rmtree(waits, ignore_errors=True)
        waits.mkdir()
        for n, reading in enumerate(readings, 1):
            (waits / str(n)).write_text(reading)
        (self.root / "calls").write_text("")
        result = subprocess.run(["bash", "-c", self.script],
                                text=True, capture_output=True)
        calls = len((self.root / "calls").read_text().splitlines())
        return result.returncode, calls

    DEGRADED = ('{"level":"fatal","msg":"application \'app\' health state has '
                'transitioned from Healthy to Degraded"}')
    RPC = '{"level":"fatal","msg":"rpc error: code = Unavailable desc = 504"}'
    TIMEOUT_THEN_RPC = ('This is the state of the app after `wait` timed out:\n'
                        '{"level":"fatal","msg":"rpc error: code = Canceled desc = '
                        'context canceled"}')
    TIMEOUT = ('This is the state of the app after `wait` timed out:\n'
               '{"level":"fatal","msg":"timed out (5s) waiting for app"}')

    def test_degraded_transition_is_retried(self):
        self.assertEqual(self.wait(self.DEGRADED, "ok"), (0, 2))

    def test_rpc_error_is_still_retried(self):
        self.assertEqual(self.wait(self.RPC, "ok"), (0, 2))

    def test_timeout_is_not_retried(self):
        self.assertEqual(self.wait(self.TIMEOUT, "ok"), (1, 1))

    def test_api_error_after_a_timeout_is_not_retried(self):
        # The CLI's timeout handler can die with an API error after its banner.
        self.assertEqual(self.wait(self.TIMEOUT_THEN_RPC, "ok"), (1, 1))

    def test_degraded_on_every_attempt_fails_after_the_last(self):
        self.assertEqual(self.wait(self.DEGRADED, self.DEGRADED, self.DEGRADED, "ok"),
                         (1, 3))

    def test_other_failure_is_not_retried(self):
        self.assertEqual(self.wait('{"level":"fatal","msg":"permission denied"}', "ok"),
                         (1, 1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
