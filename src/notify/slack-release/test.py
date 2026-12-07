#!/usr/bin/env python3
"""Behavioural tests for the release announcement renderer and its composite.

Usage: python3 src/notify/slack-release/test.py
"""
import http.server
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import render  # noqa: E402

REPO_URL = "https://github.com/LerianStudio/example-service"
RUN_URL = REPO_URL + "/actions/runs/1000"

RELEASES = [
    {"tag_name": "v1.3.0", "draft": False, "created_at": "2026-12-05T10:00:00Z"},
    {"tag_name": "v1.3.0-rc.2", "draft": False, "created_at": "2026-12-04T10:00:00Z"},
    {"tag_name": "v1.3.0-beta.1", "draft": False, "created_at": "2026-12-02T10:00:00Z"},
    {"tag_name": "v1.4.0-beta.1", "draft": True, "created_at": "2026-12-06T10:00:00Z"},
    {"tag_name": "v1.2.1", "draft": False, "created_at": "2026-11-20T10:00:00Z"},
    {"tag_name": "v1.2.0", "draft": False, "created_at": "2026-11-01T10:00:00Z"},
]


def base_env(**extra):
    env = {
        "PRODUCT_NAME": "Example",
        "RELEASE_TAG": "v1.3.0",
        "COLOR": "#36a64f",
        "CHANNEL": "releases",
        "ICON_EMOJI": ":rocket:",
        "WORKFLOW_NAME": "Release",
        "REPO": "LerianStudio/example-service",
        "ACTOR": "dev",
        "BRANCH": "main",
        "SHA": "077cbf7ab433c8b9ea31c0f76aa3b67f16650cbe",
        "SERVER_URL": "https://github.com",
        "RUN_URL": RUN_URL,
    }
    env.update(extra)
    return env


def attachment(payload):
    return payload["attachments"][0]


def lines(payload):
    return attachment(payload)["text"].split("\n")


def buttons(payload):
    return {a["text"]: a["url"] for a in attachment(payload).get("actions", [])}


class TagType(unittest.TestCase):
    def test_classification(self):
        cases = {
            "v1.2.3": "stable", "1.2.3": "stable", "v1.2.3+build.4": "stable",
            "v1.2.3-beta.4": "beta", "v1.2.3-RC.1": "rc", "v1.2.3-alpha": "alpha",
            "release-2026": "unknown", "": "unknown",
        }
        for tag, kind in cases.items():
            self.assertEqual(render.tag_type(tag), kind, tag)


class PreviousTag(unittest.TestCase):
    def test_stable_follows_previous_stable(self):
        self.assertEqual(render.previous_tag(RELEASES, "v1.3.0"), "v1.2.1")

    def test_prerelease_follows_any_release(self):
        self.assertEqual(render.previous_tag(RELEASES, "v1.3.0-rc.2"), "v1.3.0-beta.1")

    def test_drafts_ignored(self):
        # A stable draft between v1.3.0 and v1.5.0 would win without the filter.
        releases = RELEASES + [{"tag_name": "v1.4.0", "draft": True}]
        self.assertEqual(render.previous_tag(releases, "v1.5.0"), "v1.3.0")

    def test_first_release_has_none(self):
        self.assertEqual(render.previous_tag(RELEASES, "v1.2.0"), "")

    def test_tag_need_not_be_listed(self):
        self.assertEqual(render.previous_tag(RELEASES, "v9.9.9"), "v1.3.0")
        self.assertEqual(render.previous_tag([], "v1.3.0"), "")

    def test_not_semver_has_none(self):
        self.assertEqual(render.previous_tag(RELEASES, "release-2026"), "")

    def test_maintenance_line_stays_on_its_line(self):
        # Release dates interleave: v1.8.1 ships after v2.3.0. Order is semver.
        releases = [
            {"tag_name": "v2.3.1", "draft": False},
            {"tag_name": "v1.8.1", "draft": False},
            {"tag_name": "v2.3.0", "draft": False},
            {"tag_name": "v1.8.0", "draft": False},
        ]
        self.assertEqual(render.previous_tag(releases, "v2.3.1"), "v2.3.0")
        self.assertEqual(render.previous_tag(releases, "v1.8.1"), "v1.8.0")

    def test_prerelease_named_stable_is_a_prerelease(self):
        releases = [{"tag_name": t, "draft": False} for t in ("v1.9.0", "v2.0.0-rc.1", "v2.0.0-stable.1")]
        self.assertEqual(render.previous_tag(releases, "v2.0.0"), "v1.9.0")
        self.assertEqual(render.previous_tag(releases, "v2.0.0-stable.1"), "v2.0.0-rc.1")

    def test_prerelease_identifiers_compare_numerically(self):
        releases = [{"tag_name": t, "draft": False} for t in
                    ("v4.7.0-beta.9", "v4.7.0-beta.10", "v4.7.0-alpha.50", "v4.6.0", "v4.7.0-beta.98")]
        self.assertEqual(render.previous_tag(releases, "v4.7.0-beta.11"), "v4.7.0-beta.10")
        self.assertEqual(render.previous_tag(releases, "v4.7.0-beta.1"), "v4.7.0-alpha.50")
        self.assertEqual(render.previous_tag(releases, "v4.7.0-alpha.1"), "v4.6.0")
        self.assertEqual(render.previous_tag(releases, "v4.7.0"), "v4.6.0")


class Message(unittest.TestCase):
    def test_stable_layout(self):
        payload, previous = render.render(RELEASES, base_env())
        self.assertEqual(previous, "v1.2.1")
        self.assertEqual(lines(payload), [
            "📦 *Product:* Example | *Version:* `v1.3.0` | *Repository:* example-service",
            "🏷️ *Type:* stable | *Previous:* `v1.2.1`",
            "📌 *Branch:* `main` | *Commit:* `077cbf7`",
        ])
        att = attachment(payload)
        self.assertEqual(att["color"], "#36a64f")
        self.assertEqual(att["author_name"], "dev")
        self.assertEqual(att["author_link"], "https://github.com/dev")
        self.assertEqual(att["author_icon"], "https://github.com/dev.png?size=32")
        self.assertEqual(att["footer"], "Workflow: Release")
        self.assertEqual(att["title"], "🚀 New Release Published")
        self.assertEqual(att["title_link"], REPO_URL + "/releases/tag/v1.3.0")
        self.assertEqual(att["fallback"], "🚀 New Release Published: Example v1.3.0 (example-service)")
        self.assertEqual(att["mrkdwn_in"], ["text"])
        self.assertEqual(buttons(payload), {
            "📦 View release": REPO_URL + "/releases/tag/v1.3.0",
            "🔍 View run": RUN_URL,
            "🔀 Compare": REPO_URL + "/compare/v1.2.1...v1.3.0",
        })
        self.assertEqual(payload["channel"], "releases")
        self.assertEqual(payload["icon_emoji"], ":rocket:")

    def test_prerelease_type(self):
        payload, _ = render.render(RELEASES, base_env(RELEASE_TAG="v1.3.0-rc.2"))
        self.assertEqual(lines(payload)[1], "🏷️ *Type:* rc | *Previous:* `v1.3.0-beta.1`")

    def test_explicit_previous_wins(self):
        payload, previous = render.render(RELEASES, base_env(PREVIOUS_TAG="v1.0.0"))
        self.assertEqual(previous, "v1.0.0")
        self.assertEqual(buttons(payload)["🔀 Compare"], REPO_URL + "/compare/v1.0.0...v1.3.0")

    def test_no_previous_drops_line_part_and_button(self):
        payload, previous = render.render([], base_env())
        self.assertEqual(previous, "")
        self.assertEqual(lines(payload)[1], "🏷️ *Type:* stable")
        self.assertNotIn("🔀 Compare", buttons(payload))

    def test_custom_color_and_no_overrides(self):
        payload, _ = render.render([], base_env(COLOR="#ff0000", CHANNEL="", ICON_EMOJI=""))
        self.assertEqual(attachment(payload)["color"], "#ff0000")
        self.assertNotIn("channel", payload)
        self.assertNotIn("icon_emoji", payload)

    def test_empty_color_defaults_green(self):
        payload, _ = render.render([], base_env(COLOR=""))
        self.assertEqual(attachment(payload)["color"], "#36a64f")

    def test_product_name_and_branch_escaped(self):
        payload, _ = render.render([], base_env(PRODUCT_NAME="<!channel> & co", BRANCH="feat/<x>"))
        text = attachment(payload)["text"]
        self.assertIn("*Product:* &lt;!channel&gt; &amp; co |", text)
        self.assertIn("`feat/&lt;x&gt;`", text)
        self.assertNotIn("<!channel>", json.dumps(payload, ensure_ascii=False))

    def test_tag_quoted_in_urls(self):
        payload, _ = render.render([], base_env(RELEASE_TAG="v1.0.0+a/b"))
        self.assertEqual(buttons(payload)["📦 View release"], REPO_URL + "/releases/tag/v1.0.0%2Ba%2Fb")

    def test_no_actor_no_author(self):
        payload, _ = render.render([], base_env(ACTOR=""))
        self.assertNotIn("author_name", attachment(payload))
        self.assertEqual(attachment(payload)["footer"], "Workflow: Release")

    def test_no_branch(self):
        payload, _ = render.render([], base_env(BRANCH=""))
        self.assertEqual(lines(payload)[2], "📌 *Commit:* `077cbf7`")

    def test_product_defaults_to_repo(self):
        payload, _ = render.render([], base_env(PRODUCT_NAME=""))
        self.assertEqual(lines(payload)[0], "📦 *Product:* example-service | *Version:* `v1.3.0`")
        self.assertEqual(attachment(payload)["fallback"], "🚀 New Release Published: example-service v1.3.0")

    def test_product_named_as_repo_is_not_repeated(self):
        for product in ("example-service", "Example Service", "EXAMPLE_SERVICE"):
            payload, _ = render.render([], base_env(PRODUCT_NAME=product))
            self.assertEqual(lines(payload)[0], f"📦 *Product:* {product} | *Version:* `v1.3.0`", product)

    def test_long_product_named_as_repo(self):
        repo = "a" * 120
        payload, _ = render.render([], base_env(REPO=f"LerianStudio/{repo}", PRODUCT_NAME=repo.upper()))
        self.assertNotIn("Repository", attachment(payload)["text"])

    def test_backtick_does_not_close_code_spans(self):
        payload, _ = render.render([], base_env(RELEASE_TAG="v1`x`", PREVIOUS_TAG="v0`y", BRANCH="feat/`z`"))
        text = attachment(payload)["text"]
        self.assertIn("*Version:* `v1'x'`", text)
        self.assertIn("*Previous:* `v0'y`", text)
        self.assertIn("*Branch:* `feat/'z'`", text)

    def test_approve_button_only_when_asked(self):
        payload, _ = render.render(RELEASES, base_env())
        self.assertNotIn("✅ Approve action", buttons(payload))
        payload, _ = render.render(RELEASES, base_env(APPROVAL_URL=RUN_URL))
        self.assertEqual(list(buttons(payload))[-1], "✅ Approve action")
        self.assertEqual(buttons(payload)["✅ Approve action"], RUN_URL)


class Script(unittest.TestCase):
    def run_script(self, releases_arg, env):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            proc = subprocess.run(
                [sys.executable, str(HERE / "render.py")] + ([releases_arg] if releases_arg is not None else []),
                env=dict(os.environ, GITHUB_OUTPUT=str(out), **env),
                capture_output=True, text=True, check=True,
            )
            return json.loads(proc.stdout), out.read_text()

    def test_reads_listing_and_writes_output(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(RELEASES, handle)
        try:
            payload, output = self.run_script(handle.name, base_env())
        finally:
            os.unlink(handle.name)
        self.assertIn("🔀 Compare", buttons(payload))
        self.assertEqual(output, "previous-tag=v1.2.1\n")

    def test_missing_or_bad_listing_still_renders(self):
        for arg in (None, "", "/nonexistent.json"):
            payload, output = self.run_script(arg, base_env())
            self.assertEqual(lines(payload)[1], "🏷️ *Type:* stable")
            self.assertEqual(output, "previous-tag=\n")


def step_script(name):
    """The `run:` block of the action step called `name`."""
    text = (HERE / "action.yml").read_text()
    block = text.split(f"- name: {name}\n", 1)[1]
    body = block.split("run: |\n", 1)[1]
    lines = []
    for raw in body.split("\n"):
        if raw.strip() and not raw.startswith("        "):
            break
        lines.append(raw[8:])
    return "\n".join(lines)


class Steps(unittest.TestCase):
    """Runs the action's own shell steps: a failure path must end as documented."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        # `gh` always fails; `timeout` may be missing where the tests run.
        (self.bin / "gh").write_text("#!/bin/sh\necho boom >&2\nexit 1\n")
        (self.bin / "timeout").write_text('#!/bin/sh\nshift\nexec "$@"\n')
        for tool in ("gh", "timeout"):
            (self.bin / tool).chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def run_step(self, name, **env):
        out = self.dir / "output"
        out.write_text("")
        proc = subprocess.run(
            ["bash", "-c", step_script(name)],
            env=dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}",
                     RUNNER_TEMP=str(self.dir), GITHUB_OUTPUT=str(out), **env),
            capture_output=True, text=True,
        )
        outputs = dict(l.split("=", 1) for l in out.read_text().splitlines() if "=" in l)
        return proc, outputs

    def serve(self, status):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(status)
                self.end_headers()
                self.wfile.write(b"ok" if status == 200 else b"invalid_token")

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/hook"

    def payload(self):
        path = self.dir / "payload.json"
        path.write_text('{"attachments": []}')
        return str(path)

    def test_send_accepted(self):
        proc, outputs = self.run_step("Send the announcement", SLACK_URL=self.serve(200), PAYLOAD=self.payload())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(outputs, {"sent": "true"})

    def test_send_refused_fails_the_step(self):
        proc, outputs = self.run_step("Send the announcement", SLACK_URL=self.serve(403), PAYLOAD=self.payload())
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(outputs, {"sent": "false"})
        self.assertIn("::error::Slack refused the release announcement (HTTP 403): invalid_token", proc.stdout)

    def test_send_accepted_body_cut_off(self):
        # Slack answers 200, then the connection drops before the body: curl
        # exits non-zero, but the message was posted.
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Length", "100")
                self.end_headers()
                self.wfile.write(b"ok")
                self.close_connection = True

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/hook"
        proc, outputs = self.run_step("Send the announcement", SLACK_URL=url, PAYLOAD=self.payload())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(outputs, {"sent": "true"})

    def test_send_unreachable_fails_the_step(self):
        proc, outputs = self.run_step("Send the announcement", SLACK_URL="http://127.0.0.1:9/hook", PAYLOAD=self.payload())
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(outputs, {"sent": "false"})
        self.assertIn("::error::Slack did not answer the release announcement (HTTP 000)", proc.stdout)

    def test_commit_lookup_failure_falls_back(self):
        sha = "a" * 40
        proc, outputs = self.run_step("Resolve the tag commit", REPO="o/r", RELEASE_TAG="v1.0.0", FALLBACK_SHA=sha)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(outputs, {"sha": sha})

    def test_releases_listing_failure_warns(self):
        proc, outputs = self.run_step("List the repository's releases", REPO="o/r")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(outputs, {})
        self.assertIn("::warning::Could not list the releases", proc.stdout)

    def test_render_without_listing(self):
        proc, outputs = self.run_step(
            "Render the announcement", GITHUB_ACTION_PATH=str(HERE), RELEASES_FILE="",
            **{k: v for k, v in base_env().items()})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(outputs["previous-tag"], "")
        doc = json.loads(Path(outputs["payload"]).read_text())
        self.assertEqual(lines(doc)[1], "🏷️ *Type:* stable")


class Composite(unittest.TestCase):
    """The action never interpolates an expression into a shell."""

    def test_no_expression_in_run_blocks(self):
        text = (HERE / "action.yml").read_text()
        for block in re.findall(r"run: \|\n((?:        .*\n|\n)+)", text):
            self.assertNotIn("${{", block)

    def test_no_third_party_sender(self):
        self.assertNotIn("uses:", (HERE / "action.yml").read_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
