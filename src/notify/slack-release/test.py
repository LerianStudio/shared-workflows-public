#!/usr/bin/env python3
"""Behavioural tests for the release announcement renderer and its composite.

Usage: python3 src/notify/slack-release/test.py
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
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
        releases = RELEASES + [{"tag_name": "v1.5.0", "draft": False, "created_at": "2026-12-07T10:00:00Z"}]
        self.assertEqual(render.previous_tag(releases, "v1.5.0"), "v1.3.0")

    def test_first_release_has_none(self):
        self.assertEqual(render.previous_tag(RELEASES, "v1.2.0"), "")

    def test_unknown_tag_has_none(self):
        self.assertEqual(render.previous_tag(RELEASES, "v9.9.9"), "")
        self.assertEqual(render.previous_tag([], "v1.3.0"), "")


class Message(unittest.TestCase):
    def test_stable_layout(self):
        payload, previous = render.render(RELEASES, base_env())
        self.assertEqual(previous, "v1.2.1")
        self.assertEqual(lines(payload), [
            "🚀 *Example* released *v1.3.0* in *example-service*",
            "🏷️ *Type:* stable | *Previous:* `v1.2.1`",
            "📌 *Branch:* `main` | *Commit:* `077cbf7`",
        ])
        att = attachment(payload)
        self.assertEqual(att["color"], "#36a64f")
        self.assertEqual(att["author_name"], "dev")
        self.assertEqual(att["author_link"], "https://github.com/dev")
        self.assertEqual(att["author_icon"], "https://github.com/dev.png?size=32")
        self.assertEqual(att["footer"], "Workflow: Release")
        self.assertEqual(att["fallback"], "🚀 Example released v1.3.0 in example-service")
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
        self.assertIn("*&lt;!channel&gt; &amp; co*", text)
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
        self.assertTrue(lines(payload)[0].startswith("🚀 *example-service* released"))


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


class Composite(unittest.TestCase):
    """The action never interpolates an expression into a shell."""

    def test_no_expression_in_run_blocks(self):
        text = (HERE / "action.yml").read_text()
        for block in re.findall(r"run: \|\n((?:        .*\n|\n)+)", text):
            self.assertNotIn("${{", block)

    def test_no_third_party_sender(self):
        self.assertNotIn("rtCamp", (HERE / "action.yml").read_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
