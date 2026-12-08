#!/usr/bin/env python3
"""Behavioural tests for delete.sh, which deletes the Severino card of a closed chart bump.

Usage: python3 src/notify/severino-ticket-delete/test.py

Stub `gh` and `curl` on PATH stand in for GitHub and Slack. `curl` answers each Slack method
from a canned file and records every call; the thread read answers with the thread before the
delete and, once the delete was posted, with Severino's answer. Nothing reaches the network.
"""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parent / "delete.sh"
PR_URL = "https://github.com/o/r/pull/7"
CLOSED_PR = {
    "state": "CLOSED",
    "url": PR_URL,
    "createdAt": "2026-12-01T12:00:00Z",
    "mergedAt": None,
    "labels": [{"name": "severino-ticket-sent"}],
}
ROOT_TEXT = f"<@U0SEVERINO> helm chart PR review | <{PR_URL}> | Chart: midaz"
ROOT = {"user": "U0HELMILTON", "ts": "10.1", "text": ROOT_TEXT}
CONFIRMED = {"user": "U0SEVERINO", "ts": "10.2", "text": f":white_check_mark: <https://map.example/tarefas/42|MAP-42> | PR: <{PR_URL}>"}
DELETED = {"user": "U0SEVERINO", "ts": "10.9", "text": "O card <https://map.example/tarefas/42|MAP-42> foi deletado :deleted:"}
REFUSED = {"user": "U0SEVERINO", "ts": "10.9", "text": "Desculpe, tive um problema para deletar a tarefa. :error-win:"}

GH_STUB = """#!/usr/bin/env bash
dir="$(dirname "$0")"
case "$1 $2" in
  "pr view") cat "$dir/pr.json" ;;
  *) echo "unexpected gh call: $*" >&2; exit 2 ;;
esac
"""

CURL_STUB = """#!/usr/bin/env bash
dir="$(dirname "$0")"
printf '%s\\x1f' "$@" >> "$dir/curl.calls"; printf '\\x1e' >> "$dir/curl.calls"
case "$*" in
  *conversations.list*) cat "$dir/list.json" ;;
  *conversations.history*) cat "$dir/history.json" ;;
  *conversations.replies*)
    ts=""; for a in "$@"; do case "$a" in ts=*) ts=${a#ts=} ;; esac; done
    if [ -f "$dir/posted-$ts" ]; then cat "$dir/after.json"; else cat "$dir/before.json"; fi ;;
  *chat.postMessage*)
    prev=""; for a in "$@"; do [ "$prev" = "--data" ] && ts=$(jq -r .thread_ts <<<"$a"); prev=$a; done
    touch "$dir/posted-$ts"; cat "$dir/post.json" ;;
  *) echo "unexpected curl call: $*" >&2; exit 2 ;;
esac
"""


class Run:
    def __init__(self, proc, tmp):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        path = tmp / "curl.calls"
        self.curl = [rec.split("\x1f")[:-1] for rec in path.read_text().split("\x1e") if rec] if path.exists() else []
        out = (tmp / "output").read_text() if (tmp / "output").exists() else ""
        self.outputs = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

    def calls(self, method):
        return [c for c in self.curl if f"https://slack.com/api/{method}" in c]

    @property
    def posts(self):
        return [json.loads(c[c.index("--data") + 1]) for c in self.calls("chat.postMessage")]


def thread(*messages):
    return {"ok": True, "messages": [ROOT, *messages]}


def run(pr=None, history=None, before=None, after=None, post=None, channels=None, **env_extra):
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        files = {
            "pr.json": CLOSED_PR if pr is None else pr,
            "history.json": {"ok": True, "messages": [ROOT]} if history is None else history,
            "before.json": thread(CONFIRMED) if before is None else before,
            "after.json": thread(CONFIRMED, DELETED) if after is None else after,
            "post.json": {"ok": True, "ts": "10.5"} if post is None else post,
            "list.json": {"ok": True, "channels": [{"id": "C0DEVOPS", "name": "devops-team"}]} if channels is None else channels,
        }
        for name, body in files.items():
            (tmp / name).write_text(json.dumps(body))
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
            "SLACK_BOT_TOKEN": "xoxb-hob",
            "BOT_MENTION": "U0SEVERINO",
            "SLACK_CHANNEL": "C0DEVOPS",
            "TICKET_LABEL": "severino-ticket-sent",
            "DRY_RUN": "false",
            "WAIT_SECONDS": "1",
            "POLL_SECONDS": "0",
        }
        env.update(env_extra)
        proc = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
        return Run(proc, tmp)


class SeverinoTicketDelete(unittest.TestCase):
    def test_closed_pr_deletes_its_card(self):
        r = run()
        self.assertEqual(r.code, 0, r.stderr)
        self.assertEqual(r.posts, [{"channel": "C0DEVOPS", "thread_ts": "10.1", "text": "<@U0SEVERINO> delete"}])
        self.assertEqual(r.outputs["deleted"], "1")
        self.assertIn("Severino deleted MAP-42", r.stdout)

    def test_history_starts_before_the_pr_opened(self):
        r = run()
        args = r.calls("conversations.history")[0]
        # 2026-12-01T12:00:00Z minus a minute of margin.
        self.assertIn("oldest=1796126340", args)

    def test_merged_pr_keeps_the_card(self):
        r = run(pr={**CLOSED_PR, "state": "MERGED", "mergedAt": "2026-12-02T00:00:00Z"})
        self.assertEqual(r.code, 0)
        self.assertEqual(r.curl, [])
        self.assertEqual(r.outputs["deleted"], "0")

    def test_open_pr_keeps_the_card(self):
        r = run(pr={**CLOSED_PR, "state": "OPEN"})
        self.assertEqual(r.curl, [])

    def test_pr_without_ticket_label_is_skipped(self):
        r = run(pr={**CLOSED_PR, "labels": []})
        self.assertEqual(r.code, 0)
        self.assertEqual(r.curl, [])

    def test_missing_slack_config_fails(self):
        r = run(SLACK_BOT_TOKEN="")
        self.assertEqual(r.code, 1)
        self.assertIn("slack-bot-token", r.stdout)
        self.assertEqual(r.curl, [])

    def test_only_this_prs_ticket_matches(self):
        other = {"user": "U0HELMILTON", "ts": "10.0", "text": "<@U0SEVERINO> helm chart PR review | <https://github.com/o/r/pull/70> | Chart: x"}
        r = run(history={"ok": True, "messages": [other]})
        self.assertEqual(r.code, 0)
        self.assertEqual(r.posts, [])
        self.assertIn("No Severino ticket", r.stdout)

    def test_labelled_link_matches(self):
        root = {**ROOT, "text": f"<@U0SEVERINO> helm chart PR review | <{PR_URL}|github.com/o/r/pull/7> | Chart: midaz"}
        r = run(history={"ok": True, "messages": [root]})
        self.assertEqual([p["thread_ts"] for p in r.posts], ["10.1"])

    def test_longer_pr_number_does_not_match(self):
        for link in (f"<{PR_URL}0>", f"<{PR_URL}0|x>"):
            with self.subTest(link=link):
                root = {**ROOT, "text": f"<@U0SEVERINO> helm chart PR review | {link} | Chart: midaz"}
                r = run(history={"ok": True, "messages": [root]})
                self.assertEqual(r.posts, [])

    def test_every_open_ticket_of_the_pr_is_deleted(self):
        second = {**ROOT, "ts": "11.1"}
        r = run(history={"ok": True, "messages": [second, ROOT]})
        self.assertEqual([p["thread_ts"] for p in r.posts], ["10.1", "11.1"])

    def test_closed_card_reaction_skips_the_thread(self):
        for emoji in ("done-2", "x", "deleted"):
            with self.subTest(emoji=emoji):
                root = {**ROOT, "reactions": [{"name": emoji, "count": 1}]}
                r = run(history={"ok": True, "messages": [root]})
                self.assertEqual(r.posts, [])
                self.assertEqual(r.calls("conversations.replies"), [])

    def test_thread_without_confirmation_is_skipped(self):
        r = run(before=thread())
        self.assertEqual(r.posts, [])
        self.assertIn("never confirmed", r.stdout)

    def test_already_deleted_thread_is_skipped(self):
        r = run(before=thread(CONFIRMED, DELETED))
        self.assertEqual(r.posts, [])

    def test_refusal_is_a_warning(self):
        r = run(after=thread(CONFIRMED, REFUSED))
        self.assertEqual(r.code, 0)
        self.assertIn("::warning::Severino refused to delete MAP-42", r.stdout)
        self.assertEqual(r.outputs["deleted"], "0")

    def test_no_answer_times_out_with_a_warning(self):
        r = run(after=thread(CONFIRMED))
        self.assertEqual(r.code, 0)
        self.assertIn("did not confirm the delete", r.stdout)

    def test_refused_post_is_a_warning(self):
        r = run(post={"ok": False, "error": "not_in_channel"})
        self.assertEqual(r.code, 0)
        self.assertIn("::warning::The delete reply was refused (Slack error: not_in_channel)", r.stdout)

    def test_answer_older_than_the_delete_is_ignored(self):
        old = {**DELETED, "ts": "10.3"}
        # "foi deletado" before the post would have skipped the thread; here it only shows up after,
        # with a ts older than the post, so it is not the answer.
        r = run(after=thread(CONFIRMED, old))
        self.assertIn("did not confirm the delete", r.stdout)

    def test_history_scope_error_fails_and_names_it(self):
        r = run(history={"ok": False, "error": "missing_scope"})
        self.assertEqual(r.code, 1)
        self.assertIn("channels:history", r.stdout)

    def test_channel_name_is_resolved(self):
        r = run(SLACK_CHANNEL="#devops-team")
        self.assertEqual(r.code, 0, r.stderr)
        self.assertEqual(r.posts[0]["channel"], "C0DEVOPS")
        self.assertIn("channel=C0DEVOPS", r.calls("conversations.history")[0])

    def test_unknown_channel_name_fails(self):
        r = run(SLACK_CHANNEL="#nope")
        self.assertEqual(r.code, 1)
        self.assertIn("No channel named #nope", r.stdout)

    def test_dry_run_posts_nothing(self):
        r = run(DRY_RUN="true")
        self.assertEqual(r.code, 0)
        self.assertEqual(r.posts, [])
        self.assertIn("would post <@U0SEVERINO> delete in thread 10.1 (MAP-42)", r.stdout)


if __name__ == "__main__":
    unittest.main()
