#!/usr/bin/env python3
"""Tests for chart-bump-checks: the CI read that stands in front of an --admin merge.

A regression that turns an unreadable or failing read into "green" would merge over CI, so
each verdict is pinned here. A stub `gh` on PATH replays canned `gh pr checks` answers.

ScriptVerdict drives checks.sh directly (every case of the original helm suite, plus the
called-workflow form of an ignored name); HeadPin covers the HEAD_SHA pin and the check runs
read at that commit;
CompositeOutputs runs the shipped action.yml step and reads what it writes to GITHUB_OUTPUT.

    python3 src/validate/chart-bump-checks/test.py -v
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "checks.sh"
ACTION = HERE / "action.yml"
REQUIRED = "Install + upgrade (kind)\nChart Image Refs"
GREEN = [
    {"name": "Install + upgrade (kind)", "bucket": "pass"},
    {"name": "Chart Image Refs", "bucket": "pass"},
    {"name": "Socket Security: Pull Request Alerts", "bucket": "pass"},
]
SHA = "a" * 40
OTHER_SHA = "b" * 40
# The retry sleeps are cut short so the suite stays fast.
NO_SLEEP = "sleep() { :; }; export -f sleep; "


def run_body(name):
    """The `run: |` block of the named step in action.yml, dedented."""
    lines = ACTION.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {name}")
    start = next(i for i in range(start + 1, len(lines)) if lines[i].strip() == "run: |")
    body = []
    for line in lines[start + 1:]:
        if line.strip() and not line.startswith("        "):
            break
        body.append(line[8:])
    return "\n".join(body)


def run(name, status="completed", conclusion="success"):
    """One check run as `gh api .../check-runs --jq '.check_runs[] | {name, status, conclusion}'`
    prints it; a run not completed has no conclusion."""
    return {"name": name, "status": status, "conclusion": conclusion if status == "completed" else None}


def write_stub(tmp, answers, heads=(SHA,), runs=()):
    """`gh pr checks` replays answers: each a checks list, or None for a failed call.
    `gh pr view` (the head read) replays heads: each a SHA, or None for a failed call.
    `gh api .../check-runs` prints runs one JSON object per line, as its --jq does (a str item
    is printed as is, to feed malformed output), or fails when runs is None. In all, the last
    answer repeats. Every call's arguments are appended to <tmp>/calls."""
    lines = None if runs is None else "\n".join(r if isinstance(r, str) else json.dumps(r) for r in runs)
    for prefix, items, encode in (("answer", answers, json.dumps), ("head", heads, str), ("runs", (lines,), str)):
        for i, item in enumerate(items):
            with open(os.path.join(tmp, f"{prefix}{i}"), "w") as f:
                f.write("FAIL" if item is None else encode(item))
    stub = os.path.join(tmp, "gh")
    with open(stub, "w") as f:
        f.write(
            "#!/usr/bin/env bash\n"
            f'dir="{tmp}"\n'
            'printf "%s\\n" "$*" >> "$dir/calls"\n'
            f'if [ "$1 $2" = "pr view" ]; then kind=head; last={len(heads) - 1}; elif [ "$1" = api ]; then kind=runs; last=0; else kind=answer; last={len(answers) - 1}; fi\n'
            'n=$(cat "$dir/$kind.count" 2>/dev/null || echo 0)\n'
            '[ "$n" -gt "$last" ] && n=$last\n'
            'echo $((n + 1)) > "$dir/$kind.count"\n'
            'a=$(cat "$dir/$kind$n")\n'
            'if [ "$a" = FAIL ]; then echo "HTTP 403: Resource not accessible by integration" >&2; exit 1; fi\n'
            'echo "$a"\n'
        )
    os.chmod(stub, 0o755)


def base_env(tmp):
    return {
        **os.environ,
        "PATH": f"{tmp}:{os.environ['PATH']}",
        "REPO": "o/r", "PR_NUMBER": "1",
        "REQUIRED_CHECKS": REQUIRED,
        "IGNORED_CHECKS": '["Merge routine bump"]',
        "NON_BLOCKING_PENDING": '["Validate PR title"]',
        "HEAD_SHA": "",
    }


def setUpModule():
    for command in ("bash", "jq"):
        if not shutil.which(command):
            raise RuntimeError(f"required test command missing: {command}")


class ScriptVerdict(unittest.TestCase):
    """Every case of helm's test_chart_bump_checks.py, unchanged, plus the ignore-suffix cases."""

    def verdict(self, *answers, heads=(SHA,), **overrides):
        return self.run_script(*answers, heads=heads, **overrides)[0]

    def run_script(self, *answers, heads=(SHA,), runs=(), **overrides):
        """(verdict, detail): the last stdout line and the last stderr line. The gh calls made
        are left in self.calls."""
        with tempfile.TemporaryDirectory() as tmp:
            write_stub(tmp, answers, heads, runs)
            done = subprocess.run(
                ["bash", "-c", f'{NO_SLEEP}bash "{SCRIPT}"'],
                env={**base_env(tmp), **overrides}, capture_output=True, text=True, check=True,
            )
            detail = done.stderr.strip().splitlines()
            calls = Path(tmp, "calls")
            self.calls = calls.read_text().splitlines() if calls.exists() else []
            self.stdout = done.stdout.strip().splitlines()
            return done.stdout.strip().splitlines()[-1], detail[-1] if detail else ""

    def test_all_green(self):
        self.assertEqual(self.verdict(GREEN), "green")

    def test_failed_read_then_recovered(self):
        self.assertEqual(self.verdict(None, GREEN), "green")

    def test_exhausted_reads_are_pending_not_green(self):
        self.assertEqual(self.verdict(None, None, None), "pending")

    def test_exhausted_reads_report_gh_error(self):
        verdict, detail = self.run_script(None, None, None)
        self.assertEqual(verdict, "pending")
        self.assertEqual(
            self.stdout[-2],
            "::warning::Could not read the checks of #1: HTTP 403: Resource not accessible by integration",
        )
        self.assertEqual(detail, "")

    def test_failed_check(self):
        self.assertEqual(self.verdict(GREEN + [{"name": "triage", "bucket": "fail"}]), "failed")

    def test_cancelled_check(self):
        self.assertEqual(self.verdict(GREEN + [{"name": "x", "bucket": "cancel"}]), "failed")

    def test_missing_required_check(self):
        self.assertEqual(self.verdict(GREEN[1:]), "pending")

    def test_skipped_required_check(self):
        self.assertEqual(self.verdict([{"name": "Install + upgrade (kind)", "bucket": "skipping"}] + GREEN[1:]), "pending")

    def test_other_check_pending(self):
        self.assertEqual(self.verdict(GREEN + [{"name": "Socket", "bucket": "pending"}]), "pending")

    def test_non_blocking_pending(self):
        self.assertEqual(self.verdict(GREEN + [{"name": "Validate PR title", "bucket": "pending"}]), "green")

    def test_non_blocking_failure_blocks(self):
        self.assertEqual(self.verdict(GREEN + [{"name": "Validate PR title", "bucket": "fail"}]), "failed")

    def test_ignored_check_is_left_out(self):
        self.assertEqual(self.verdict(GREEN + [{"name": "Merge routine bump", "bucket": "pending"}]), "green")

    # Added here: GitHub names a called workflow's job "<calling job id> / <job name>".
    def test_ignored_check_matches_the_called_workflow_form(self):
        prefixed = [{"name": "automerge / Merge routine bump", "bucket": "pending"},
                    {"name": "a / b / Merge routine bump", "bucket": "fail"}]
        self.assertEqual(self.verdict(GREEN + prefixed), "green")

    def test_ignored_check_does_not_match_a_bare_suffix(self):
        for name in ("Not Merge routine bump", "x/Merge routine bump", "Merge routine bump / x"):
            with self.subTest(name=name):
                self.assertEqual(self.verdict(GREEN + [{"name": name, "bucket": "fail"}]), "failed")


class HeadPin(unittest.TestCase):
    """HEAD_SHA: `gh pr checks` reads the live head, so the verdict holds only when the head
    read before and after the checks is HEAD_SHA both times."""

    run_script = ScriptVerdict.run_script

    def test_unmoved_head_keeps_the_verdict(self):
        self.assertEqual(self.run_script(GREEN, HEAD_SHA=SHA), ("green", "All checks green."))
        failed = GREEN + [{"name": "triage", "bucket": "fail"}]
        self.assertEqual(self.run_script(failed, HEAD_SHA=SHA)[0], "failed")

    def test_head_moved_before_the_read_is_pending(self):
        verdict, detail = self.run_script(GREEN, heads=(OTHER_SHA, SHA), HEAD_SHA=SHA)
        self.assertEqual(verdict, "pending")
        self.assertEqual(detail, f"Head of #1 moved: expected {SHA}, read {OTHER_SHA} before and {SHA} after the checks")

    def test_head_moved_during_the_read_is_pending(self):
        verdict, detail = self.run_script(GREEN, heads=(SHA, OTHER_SHA), HEAD_SHA=SHA)
        self.assertEqual(verdict, "pending")
        self.assertIn("moved", detail)

    def test_failure_on_a_moved_head_is_pending_not_failed(self):
        failed = GREEN + [{"name": "triage", "bucket": "fail"}]
        self.assertEqual(self.run_script(failed, heads=(OTHER_SHA,), HEAD_SHA=SHA)[0], "pending")

    def test_unreadable_head_is_pending(self):
        verdict, detail = self.run_script(GREEN, heads=(None,), HEAD_SHA=SHA)
        self.assertEqual(verdict, "pending")
        self.assertIn("read nothing before and nothing after", detail)

    def test_unpinned_never_reads_the_head(self):
        self.assertEqual(self.run_script(GREEN, heads=(None,))[0], "green")

    # `gh pr checks` keeps the completed run over a queued re-run of the same check
    # (cli/cli#14371), so a re-run required check still reads as pass there.
    def test_queued_rerun_of_a_passed_check_is_pending(self):
        verdict, detail = self.run_script(GREEN, runs=(run("Install + upgrade (kind)", "queued"),), HEAD_SHA=SHA)
        self.assertEqual(verdict, "pending")
        self.assertEqual(detail, f"Not yet. Check runs not completed at {SHA}: Install + upgrade (kind)")

    def test_failure_wins_over_an_unfinished_run(self):
        failed = GREEN + [{"name": "Lint", "bucket": "fail"}]
        verdict, detail = self.run_script(failed, runs=(run("Install + upgrade (kind)", "in_progress"),), HEAD_SHA=SHA)
        self.assertEqual((verdict, detail), ("failed", "Checks failed: Lint"))

    def test_unfinished_ignored_and_non_blocking_runs_do_not_hold(self):
        runs = [run(name, "queued") for name in ("automerge / Merge routine bump", "Merge routine bump", "Validate PR title")]
        self.assertEqual(self.run_script(GREEN, runs=runs, HEAD_SHA=SHA)[0], "green")

    def test_unreadable_check_runs_are_pending(self):
        verdict, detail = self.run_script(GREEN, runs=None, HEAD_SHA=SHA)
        self.assertEqual(verdict, "pending")
        self.assertEqual(detail, f"Could not read the check runs of {SHA}")

    def test_malformed_check_runs_are_pending(self):
        for runs in (("not json",), ('"a string"',), ('{"status": "completed"}',)):
            with self.subTest(runs=runs):
                verdict, detail = self.run_script(GREEN, runs=runs, HEAD_SHA=SHA)
                self.assertEqual((verdict, detail), ("pending", f"Could not read the check runs of {SHA}"))

    def test_unpinned_never_reads_the_check_runs(self):
        failing = (run("Install + upgrade (kind)", conclusion="failure"),)
        self.assertEqual(self.run_script(GREEN, runs=failing)[0], "green")
        self.assertFalse(any(c.startswith("api ") for c in self.calls), self.calls)

    # The latest run per name, asked for explicitly: filter=latest is the API default.
    def test_check_runs_read_asks_for_the_latest_run_of_each_name(self):
        self.run_script(GREEN, HEAD_SHA=SHA)
        api = [c for c in self.calls if c.startswith("api ")]
        self.assertEqual(len(api), 1, self.calls)
        self.assertIn(f"repos/o/r/commits/{SHA}/check-runs?per_page=100&filter=latest", api[0])

    def test_completed_runs_at_the_head_keep_green(self):
        runs = [run("Install + upgrade (kind)"), run("Chart Image Refs"), run("Lint", conclusion="skipped"), run("Docs", conclusion="neutral")]
        self.assertEqual(self.run_script(GREEN, runs=runs, HEAD_SHA=SHA), ("green", "All checks green."))

    # The SHA-bound read is authoritative: a re-run that completed as failure after the pass
    # `gh pr checks` still shows (it read before the re-run ended, or kept the older run) fails.
    def test_rerun_completed_as_failure_after_a_pass_is_failed(self):
        runs = (run("Install + upgrade (kind)", conclusion="failure"), run("Chart Image Refs"))
        verdict, detail = self.run_script(GREEN, runs=runs, HEAD_SHA=SHA)
        self.assertEqual((verdict, detail), ("failed", "Checks failed: Install + upgrade (kind)"))

    def test_rerun_cancelled_is_failed(self):
        runs = (run("Install + upgrade (kind)", conclusion="cancelled"),)
        self.assertEqual(self.run_script(GREEN, runs=runs, HEAD_SHA=SHA), ("failed", "Checks failed: Install + upgrade (kind)"))

    def test_every_other_unsuccessful_conclusion_is_failed(self):
        for conclusion in ("timed_out", "action_required", "startup_failure", "stale", None):
            with self.subTest(conclusion=conclusion):
                runs = (run("Socket Security: Pull Request Alerts", conclusion=conclusion),)
                self.assertEqual(self.run_script(GREEN, runs=runs, HEAD_SHA=SHA)[0], "failed")

    def test_failed_run_and_failed_check_are_listed_once(self):
        failed = GREEN + [{"name": "Lint", "bucket": "fail"}]
        runs = (run("Lint", conclusion="failure"), run("Chart Image Refs", conclusion="failure"))
        self.assertEqual(self.run_script(failed, runs=runs, HEAD_SHA=SHA), ("failed", "Checks failed: Lint,Chart Image Refs"))

    # A non-blocking check may be pending, never failed, at the head as in `gh pr checks`.
    def test_non_blocking_failed_run_blocks(self):
        runs = (run("Validate PR title", conclusion="failure"),)
        self.assertEqual(self.run_script(GREEN, runs=runs, HEAD_SHA=SHA)[0], "failed")

    def test_ignored_failing_run_stays_green(self):
        runs = (run("automerge / Merge routine bump", conclusion="failure"), run("Merge routine bump", conclusion="cancelled"))
        self.assertEqual(self.run_script(GREEN, runs=runs, HEAD_SHA=SHA), ("green", "All checks green."))

    # Decided: a skipped or neutral latest run of a required check is not a pass, even when
    # `gh pr checks` shows an older pass of that name. It holds at pending, the way a required
    # check `gh pr checks` itself reports as skipping does (test_skipped_required_check).
    def test_required_check_whose_latest_run_is_skipped_is_pending(self):
        for conclusion in ("skipped", "neutral"):
            with self.subTest(conclusion=conclusion):
                runs = (run("Install + upgrade (kind)", conclusion=conclusion), run("Chart Image Refs"))
                verdict, detail = self.run_script(GREEN, runs=runs, HEAD_SHA=SHA)
                self.assertEqual(verdict, "pending")
                self.assertEqual(detail, "Not yet. Required not passed: Install + upgrade (kind); . Pending: none")

    # A required check reported as a commit status has no check run: `gh pr checks` decides.
    def test_required_check_without_a_run_at_the_head_follows_gh_pr_checks(self):
        self.assertEqual(self.run_script(GREEN, runs=(run("Chart Image Refs"),), HEAD_SHA=SHA)[0], "green")


class CompositeOutputs(unittest.TestCase):
    """The action.yml step sets verdict and detail itself; callers no longer parse the streams."""

    def run_step(self, *answers, expect_failure=False, heads=(SHA,), **overrides):
        with tempfile.TemporaryDirectory() as tmp:
            write_stub(tmp, answers or (GREEN,), heads)
            output = Path(tmp) / "output"
            output.touch()
            env = {
                **base_env(tmp),
                "GITHUB_OUTPUT": str(output),
                "GITHUB_ACTION_PATH": str(HERE),
                "RUNNER_TEMP": tmp,
                "GH_TOKEN": "fixture-token",
                **overrides,
            }
            completed = subprocess.run(
                ["bash", "-c", NO_SLEEP + run_body("Evaluate pull request checks")],
                env=env, capture_output=True, text=True, timeout=30,
            )
            log = completed.stdout + completed.stderr
            if expect_failure:
                self.assertNotEqual(completed.returncode, 0, log)
                self.assertEqual(output.read_text(), "", "a refused input must set no output")
                return log
            self.assertEqual(completed.returncode, 0, log)
            return dict(line.split("=", 1) for line in output.read_text().splitlines())

    def test_green_sets_verdict_and_detail(self):
        self.assertEqual(self.run_step(GREEN), {"verdict": "green", "detail": "All checks green."})

    def test_failed_names_the_failed_checks(self):
        values = self.run_step(GREEN + [{"name": "triage", "bucket": "fail"},
                                        {"name": "lint", "bucket": "cancel"}])
        self.assertEqual(values, {"verdict": "failed", "detail": "Checks failed: triage,lint"})

    def test_pending_names_missing_and_pending(self):
        values = self.run_step(GREEN[1:] + [{"name": "Socket", "bucket": "pending"}])
        self.assertEqual(values["verdict"], "pending")
        self.assertEqual(
            values["detail"],
            "Not yet. Required not passed: Install + upgrade (kind); . Pending: Socket",
        )

    def test_unreadable_checks_are_pending_with_a_reason(self):
        values = self.run_step(None, None, None)
        self.assertEqual(values, {
            "verdict": "pending",
            "detail": "Could not read the checks of #1: HTTP 403: Resource not accessible by integration",
        })

    def test_defaults_ignore_and_wait_on_nothing(self):
        values = self.run_step(GREEN + [{"name": "Merge routine bump", "bucket": "pending"}],
                               IGNORED_CHECKS="[]", NON_BLOCKING_PENDING="[]")
        self.assertEqual(values["verdict"], "pending")

    def test_empty_required_checks_is_refused(self):
        log = self.run_step(GREEN, expect_failure=True, REQUIRED_CHECKS=" \n ")
        self.assertIn("required-checks is empty", log)

    def test_malformed_ignored_checks_is_refused(self):
        log = self.run_step(GREEN, expect_failure=True, IGNORED_CHECKS="Merge routine bump")
        self.assertIn("IGNORED_CHECKS must be a JSON list", log)

    def test_non_string_non_blocking_pending_is_refused(self):
        log = self.run_step(GREEN, expect_failure=True, NON_BLOCKING_PENDING='{"a": 1}')
        self.assertIn("NON_BLOCKING_PENDING must be a JSON list", log)

    def test_head_sha_reaches_the_script(self):
        values = self.run_step(GREEN, HEAD_SHA=SHA)
        self.assertEqual(values, {"verdict": "green", "detail": "All checks green."})

    def test_moved_head_sets_pending_with_the_reason(self):
        values = self.run_step(GREEN, heads=(OTHER_SHA,), HEAD_SHA=SHA)
        self.assertEqual(values["verdict"], "pending")
        self.assertTrue(values["detail"].startswith("Head of #1 moved"), values["detail"])

    def test_malformed_head_sha_is_refused(self):
        log = self.run_step(GREEN, expect_failure=True, HEAD_SHA="main")
        self.assertIn("head-sha must be a 40-character", log)

    def test_non_numeric_pr_number_is_refused(self):
        log = self.run_step(GREEN, expect_failure=True, PR_NUMBER="1; echo pwned")
        self.assertIn("pr-number must be a positive integer", log)

    def test_script_without_a_verdict_fails_closed(self):
        with tempfile.TemporaryDirectory() as fake_action:
            Path(fake_action, "checks.sh").write_text("echo 'All checks green.' >&2\necho maybe\n")
            log = self.run_step(GREEN, expect_failure=True, GITHUB_ACTION_PATH=fake_action)
        self.assertIn("ended without a verdict", log)

    def test_script_crash_fails_closed(self):
        with tempfile.TemporaryDirectory() as fake_action:
            Path(fake_action, "checks.sh").write_text("echo green\nexit 3\n")
            self.run_step(GREEN, expect_failure=True, GITHUB_ACTION_PATH=fake_action)


if __name__ == "__main__":
    unittest.main()
