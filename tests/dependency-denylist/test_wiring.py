#!/usr/bin/env python3
"""The dependency denylist is wired from the org variable to the PR comment.

A broken link anywhere in the chain fails silently: the check runs and nobody
sees it, or its failure never blocks. These assertions follow the chain.
"""

import os
import unittest

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def load(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return yaml.load(handle, Loader=yaml.BaseLoader)


class WiringTest(unittest.TestCase):
    def setUp(self):
        self.pv = load(".github/workflows/pr-validation.yml")
        self.job = self.pv["jobs"]["dependency-denylist"]
        self.blocking = self.pv["jobs"]["blocking-checks"]

    def step(self, job, step_id):
        return next(s for s in job["steps"] if s.get("id") == step_id)

    def test_runs_only_with_a_denylist_on_ready_pull_requests(self):
        condition = self.job["if"]
        self.assertIn("vars.DEPENDENCY_DENYLIST != ''", condition)
        self.assertIn("github.event_name == 'pull_request'", condition)
        self.assertIn("github.event.pull_request.draft != true", condition)

    def test_reads_the_variable_and_never_aborts_its_job(self):
        step = self.step(self.job, "check")
        self.assertEqual(step["continue-on-error"], "true")
        self.assertIn("src/validate/dependency-denylist@", step["uses"])
        self.assertEqual(step["with"]["denylist"], "${{ vars.DEPENDENCY_DENYLIST }}")
        self.assertIn("inputs.dry_run", step["with"]["dry-run"])

    def test_no_new_workflow_input(self):
        # The list is the variable, not an input: one edit reaches every caller.
        on = self.pv.get("on") or self.pv.get(True)
        self.assertFalse([name for name in on["workflow_call"]["inputs"] if "denylist" in name])

    def test_blocking_checks_names_no_denylist_action(self):
        # GitHub fetches every action of a job before any `if:`: with the composite
        # inside Blocking Checks, that job would depend on it even when off.
        for step in self.blocking["steps"]:
            self.assertNotIn("dependency-denylist", step.get("uses", ""))
        self.assertIn("dependency-denylist", self.blocking["needs"])

    def test_outcome_blocks_through_collect(self):
        collect = self.step(self.blocking, "collect")
        outcome = collect["with"]["dependency-denylist-outcome"]
        self.assertIn("needs.dependency-denylist.result == 'skipped' && 'skipped'", outcome)
        self.assertIn("needs.dependency-denylist.result != 'success' && 'failure'", outcome)
        action = load("src/validate/pr-blocking-collect/action.yml")
        self.assertIn('[ "${DEPENDENCY_DENYLIST}" = "failure" ]', action["runs"]["steps"][0]["run"])

    def test_result_and_detail_reach_the_comment_summary_and_slack(self):
        outputs = self.blocking["outputs"]
        self.assertIn("steps.collect.outputs.dependency_denylist", outputs["dependency-denylist-result"])
        self.assertIn("needs.dependency-denylist.outputs.detail", outputs["dependency-denylist-detail"])
        jobs = self.pv["jobs"]
        reporter = next(s for s in jobs["pr-validation-report"]["steps"] if "pr-validation-reporter" in s.get("uses", ""))
        self.assertIn("dependency-denylist-result", reporter["with"]["dependency-denylist-result"])
        self.assertIn("dependency-denylist-detail", reporter["with"]["dependency-denylist-detail"])
        summary = next(s for s in jobs["pr-checks-summary"]["steps"] if "pr-checks-summary" in s.get("uses", ""))
        self.assertIn("dependency-denylist-result", summary["with"]["dependency-denylist-result"])
        notify = jobs["notify"]["with"]
        self.assertIn("dependency-denylist-result == 'failure'", notify["status"])
        self.assertIn("'Dependency Denylist'", notify["failed_jobs"])

    def test_reporter_renders_row_and_detail(self):
        script = load("src/notify/pr-validation-reporter/action.yml")["runs"]["steps"][1]["with"]["script"]
        self.assertIn("label: 'Dependency Denylist'", script)
        self.assertIn("DEPENDENCY_DENYLIST_DETAIL", script)

    def test_new_composite_inputs_are_optional_and_neutral(self):
        cases = (
            ("src/validate/pr-blocking-collect/action.yml", "dependency-denylist-outcome", "skipped"),
            ("src/validate/pr-checks-summary/action.yml", "dependency-denylist-result", "skipped"),
            ("src/notify/pr-validation-reporter/action.yml", "dependency-denylist-result", "skipped"),
            ("src/notify/pr-validation-reporter/action.yml", "dependency-denylist-detail", ""),
            ("src/validate/dependency-denylist/action.yml", "denylist", ""),
        )
        for path, key, default in cases:
            with self.subTest(path=path, input=key):
                entry = load(path)["inputs"][key]
                self.assertEqual(entry["required"], "false")
                self.assertEqual(entry["default"], default)


if __name__ == "__main__":
    unittest.main(verbosity=1)
