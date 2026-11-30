#!/usr/bin/env python3
"""Behavioural tests for ticket.sh, the Severino review ticket of a chart bump.

Usage: python3 src/notify/severino-ticket/test.py

Stub `gh` and `curl` on PATH stand in for GitHub and Slack: `gh pr view` replays a canned
pull request, `gh api` (the labels call) and `curl` record their arguments, and both append to
one order log, so the veto label is seen landing before the Slack call. Nothing reaches
the network. Severino parses the message text, so its exact bytes are pinned here.
"""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parent / "ticket.sh"
PR_URL = "https://github.com/o/r/pull/7"
OPEN_PR = {
    "state": "OPEN",
    "url": PR_URL,
    "headRefName": "update/midaz/v3.5.0-20261130120000",
    "labels": [{"name": "chart-bump"}],
}
SLACK_OK = {"ok": True, "ts": "1.2"}

GH_STUB = """#!/usr/bin/env bash
dir="$(dirname "$0")"
printf '%s\\x1f' "$@" >> "$dir/gh.calls"; printf '\\x1e' >> "$dir/gh.calls"
case "$1 $2" in
  "pr view") cat "$dir/pr.json" ;;
  "api "*)
    if [ -n "${FAIL_LABEL:-}" ] && [ "${*: -1}" = "labels[]=$FAIL_LABEL" ]; then
      echo "label call refused" >&2; exit 1
    fi
    echo "label ${*: -1}" >> "$dir/order"; exit 0 ;;
  *) echo "unexpected gh call: $*" >&2; exit 2 ;;
esac
"""

CURL_STUB = """#!/usr/bin/env bash
dir="$(dirname "$0")"
printf '%s\\x1f' "$@" >> "$dir/curl.calls"; printf '\\x1e' >> "$dir/curl.calls"
echo slack >> "$dir/order"
cat "$dir/slack.json"
"""


class Run:
    def __init__(self, proc, tmp):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.gh = self._calls(tmp / "gh.calls")
        self.curl = self._calls(tmp / "curl.calls")
        # Label calls and the Slack post, in the order they happened.
        self.order = (tmp / "order").read_text().splitlines() if (tmp / "order").exists() else []
        out = (tmp / "output").read_text() if (tmp / "output").exists() else ""
        self.outputs = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

    @staticmethod
    def _calls(path):
        if not path.exists():
            return []
        # One record per call (\x1e), one field per argument (\x1f): the payload spans lines.
        return [rec.split("\x1f")[:-1] for rec in path.read_text().split("\x1e") if rec]

    @property
    def label_calls(self):
        return [c for c in self.gh if c[:1] == ["api"]]

    @property
    def sent_text(self):
        args = self.curl[0]
        return json.loads(args[args.index("--data") + 1])["text"]


def run(pr=None, slack=None, **env_extra):
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        (tmp / "pr.json").write_text(json.dumps(OPEN_PR if pr is None else pr))
        (tmp / "slack.json").write_text(json.dumps(SLACK_OK if slack is None else slack))
        for name, body in (("gh", GH_STUB), ("curl", CURL_STUB)):
            (tmp / name).write_text(body)
            (tmp / name).chmod(0o755)
        env = {
            **os.environ,
            "PATH": f"{tmp}:{os.environ['PATH']}",
            "GITHUB_OUTPUT": str(tmp / "output"),
            "GH_TOKEN": "x",
            "REPO": "o/r",
            "PR_NUMBER": "7",
            "SLACK_BOT_TOKEN": "xoxb-test",
            "BOT_MENTION": "U0SEVERINO",
            "SLACK_CHANNEL": "C0DEVOPS",
            "TICKET_LABEL": "severino-ticket-sent",
            "REVIEW_LABEL": "needs-human-review",
            "REASON": "",
            "CHART": "",
            "DRY_RUN": "false",
        }
        env.update(env_extra)
        proc = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
        return Run(proc, tmp)


class SeverinoTicket(unittest.TestCase):
    def test_open_pr_sends_once_and_labels(self):
        r = run(REASON="the values.yaml changed")
        self.assertEqual(r.code, 0, r.stderr)
        self.assertEqual(len(r.curl), 1)
        self.assertIn("https://slack.com/api/chat.postMessage", r.curl[0])
        self.assertIn("Authorization: Bearer xoxb-test", r.curl[0])
        self.assertEqual(
            r.sent_text,
            f"<@U0SEVERINO> helm chart PR review | {PR_URL} | Chart: midaz"
            " | Reason: the values.yaml changed",
        )
        self.assertEqual(json.loads(r.curl[0][r.curl[0].index("--data") + 1])["channel"], "C0DEVOPS")
        self.assertEqual(
            r.label_calls,
            [["api", "repos/o/r/issues/7/labels", "-f", "labels[]=needs-human-review"],
             ["api", "repos/o/r/issues/7/labels", "-f", "labels[]=severino-ticket-sent"]],
        )
        # The veto lands before Slack, the dedupe label only after Slack accepted.
        self.assertEqual(
            r.order,
            ["label labels[]=needs-human-review", "slack", "label labels[]=severino-ticket-sent"],
        )
        self.assertEqual(r.outputs, {"sent": "true"})

    def test_empty_reason_leaves_the_field_out(self):
        r = run()
        self.assertEqual(r.code, 0, r.stderr)
        self.assertEqual(r.sent_text, f"<@U0SEVERINO> helm chart PR review | {PR_URL} | Chart: midaz")

    def test_labelled_pr_sends_nothing(self):
        pr = {**OPEN_PR, "labels": [{"name": "severino-ticket-sent"}]}
        r = run(pr=pr)
        self.assertEqual(r.code, 0, r.stderr)
        self.assertEqual(r.curl, [])
        self.assertEqual(r.label_calls, [])
        self.assertEqual(r.outputs, {"sent": "false"})

    def test_closed_pr_sends_nothing(self):
        for state in ("CLOSED", "MERGED"):
            with self.subTest(state=state):
                r = run(pr={**OPEN_PR, "state": state})
                self.assertEqual(r.code, 0, r.stderr)
                self.assertEqual(r.curl, [])
                self.assertEqual(r.label_calls, [])
                self.assertEqual(r.outputs, {"sent": "false"})

    def test_dry_run_calls_neither_slack_nor_labels(self):
        r = run(DRY_RUN="true", REASON="CI failed")
        self.assertEqual(r.code, 0, r.stderr)
        self.assertEqual(r.curl, [])
        self.assertEqual(r.label_calls, [])
        self.assertIn(
            f"<@U0SEVERINO> helm chart PR review | {PR_URL} | Chart: midaz | Reason: CI failed",
            r.stdout,
        )
        self.assertEqual(r.outputs, {"sent": "false"})

    def test_dry_run_needs_no_slack_token(self):
        r = run(DRY_RUN="true", SLACK_BOT_TOKEN="")
        self.assertEqual(r.code, 0, r.stderr)
        self.assertEqual(r.curl, [])

    def test_reason_is_sanitized(self):
        r = run(REASON="a | b\nc" + "x" * 400)
        self.assertEqual(r.code, 0, r.stderr)
        reason = r.sent_text.split(" | Reason: ", 1)[1]
        self.assertTrue(reason.startswith("a / b c"))
        self.assertNotIn("|", reason)
        self.assertNotIn("\n", reason)
        self.assertEqual(len(reason), 300)
        self.assertEqual(r.sent_text.count("|"), 3)

    def test_slack_refusal_exits_1(self):
        r = run(slack={"ok": False, "error": "channel_not_found"})
        self.assertEqual(r.code, 1)
        self.assertIn("::error::Failed to send the Severino message", r.stdout)
        # The veto stays (in doubt, no auto-merge); without the dedupe label a later run retries.
        self.assertEqual(r.order, ["label labels[]=needs-human-review", "slack"])
        self.assertEqual(r.outputs, {"sent": "false"})

    def test_veto_label_failure_exits_1_without_slack(self):
        r = run(FAIL_LABEL="needs-human-review")
        self.assertEqual(r.code, 1)
        self.assertIn("::error::The needs-human-review label could not be added", r.stdout)
        # No veto, no ticket: neither Slack nor the dedupe label, so a later run tries again.
        self.assertEqual(r.curl, [])
        self.assertEqual(r.order, [])
        self.assertEqual(len(r.label_calls), 1)
        self.assertEqual(r.outputs, {"sent": "false"})

    def test_pr_text_is_escaped_for_slack(self):
        r = run(REASON="tag <!channel> & <@U0EVIL> > 1.2.3", CHART="a<b>&c")
        self.assertEqual(r.code, 0, r.stderr)
        self.assertEqual(
            r.sent_text,
            f"<@U0SEVERINO> helm chart PR review | {PR_URL} | Chart: a&lt;b&gt;&amp;c"
            " | Reason: tag &lt;!channel&gt; &amp; &lt;@U0EVIL&gt; &gt; 1.2.3",
        )

    def test_escape_follows_the_cut(self):
        # An "&" at the 300th character must not leave a half entity behind.
        r = run(REASON="x" * 299 + "&tail")
        self.assertEqual(r.code, 0, r.stderr)
        self.assertTrue(r.sent_text.endswith(" | Reason: " + "x" * 299 + "&amp;"), r.sent_text[-20:])

    def test_chart_input_wins_over_the_branch(self):
        r = run(CHART="product-console")
        self.assertEqual(r.code, 0, r.stderr)
        self.assertEqual(r.sent_text, f"<@U0SEVERINO> helm chart PR review | {PR_URL} | Chart: product-console")

    def test_chart_input_is_one_field(self):
        r = run(CHART="a|b\nc")
        self.assertEqual(r.code, 0, r.stderr)
        self.assertEqual(r.sent_text, f"<@U0SEVERINO> helm chart PR review | {PR_URL} | Chart: a/b c")

    def test_missing_slack_config_names_the_inputs(self):
        r = run(SLACK_CHANNEL="")
        self.assertEqual(r.code, 1)
        self.assertIn("slack-bot-token, bot-mention or slack-channel input is empty", r.stdout)
        self.assertEqual(r.curl, [])


if __name__ == "__main__":
    unittest.main()
