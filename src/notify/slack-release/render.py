#!/usr/bin/env python3
"""Render the Slack message announcing one release.

Usage: python3 render.py [<releases.json>]  (payload JSON on stdout)

<releases.json> is the repository's `releases` listing (every page merged into
one array), used to find the release this one follows. Absent, unreadable or
without an earlier release, the message drops the Previous line and the
Compare button. Everything else arrives through the environment, because it is
text someone else chose (a product name, a tag) and must never reach a shell as
code:

  PRODUCT_NAME    name shown in the message ("Midaz")
  RELEASE_TAG     the tag announced ("v1.2.3")
  PREVIOUS_TAG    the tag compared against; empty derives it from <releases.json>
  COLOR           sidebar colour ("#36a64f")
  CHANNEL         channel override, honoured by legacy webhooks only
  ICON_EMOJI      icon override, honoured by legacy webhooks only
  WORKFLOW_NAME   name in the footer ("Release")
  APPROVAL_URL    link of the "Approve action" button; empty leaves it out
  REPO, ACTOR, BRANCH, SHA, RUN_URL, SERVER_URL
"""
import json
import os
import re
import sys
from urllib.parse import quote

LINE_LIMIT = 1000

RELEASE_MARK = "🚀"
TITLE = "New Release Published"

SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z-]+)(?:\.[0-9A-Za-z-]+)*)?(?:\+.*)?$")


def escape(text):
    """Slack mrkdwn control characters; everything else is literal."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def clip(text, limit):
    return text if len(text) <= limit else text[: limit - 1] + "…"


def tag_type(tag):
    """v1.2.3 → stable, v1.2.3-beta.4 → beta, anything else → unknown.
    The same classification release-notification.yml filters on."""
    match = SEMVER.match(tag)
    if not match:
        return "unknown"
    return (match.group(4) or "stable").lower()


def code(text, limit):
    """Text for an inline-code span: a backtick would close it early."""
    return escape(clip(text, limit)).replace("`", "'")


def same_name(a, b):
    """True when two names differ only in case and separators
    (`Shared Workflows Public` and `shared-workflows-public`)."""
    norm = lambda n: re.sub(r"[\s_-]+", "", n).lower()  # noqa: E731
    return norm(a) == norm(b)


def precedence(tag):
    """Semver precedence key, or None for a tag that is not semver. A
    pre-release sorts below its version; its identifiers compare numerically
    when numeric, lexically otherwise, numeric below alphanumeric."""
    match = SEMVER.match(tag)
    if not match:
        return None
    core = tuple(int(match.group(i)) for i in (1, 2, 3))
    pre = tag.split("+", 1)[0].partition("-")[2]
    if not pre:
        return core + (1, ())
    ids = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split("."))
    return core + (0, ids)


def previous_tag(releases, tag):
    """The published release that precedes `tag` in semver order, not in
    time: a maintenance line releasing after the mainline (or the reverse)
    must not become the other's Previous. A stable release follows the
    previous stable one, so Compare spans the whole version and not just the
    last release candidate; a pre-release follows whichever release precedes
    it."""
    current = precedence(tag)
    if current is None:
        return ""
    # The precedence key's marker, not the display type: a pre-release
    # identifier named "stable" is still a pre-release.
    stable = current[3] == 1
    best, best_key = "", None
    for release in releases:
        if not isinstance(release, dict) or release.get("draft") or not release.get("tag_name"):
            continue
        name = release["tag_name"]
        key = precedence(name)
        if key is None or key >= current or (stable and key[3] != 1):
            continue
        if best_key is None or key > best_key:
            best, best_key = name, key
    return best


def render(releases, environ=None):
    e = environ if environ is not None else os.environ
    get = lambda k, d="": e.get(k, d)  # noqa: E731

    repo = get("REPO")
    repo_name = repo.rsplit("/", 1)[-1]
    server = get("SERVER_URL", "https://github.com")
    tag = get("RELEASE_TAG")
    full_product = get("PRODUCT_NAME") or repo_name
    product = clip(full_product, 100)
    workflow = clip(get("WORKFLOW_NAME") or "Release", 100)
    kind = tag_type(tag)
    previous = get("PREVIOUS_TAG") or previous_tag(releases, tag)

    # A title on top, as the announcement had before, then one field line
    # per topic. The product defaults to the repository's name; the
    # Repository field only shows when the two differ.
    release_url = f"{server}/{repo}/releases/tag/{quote(tag, safe='')}" if repo and tag else ""
    distinct_repo = not same_name(full_product, repo_name)
    what = f"📦 *Product:* {escape(product)} | *Version:* `{code(tag, 100)}`"
    if distinct_repo:
        what += f" | *Repository:* {escape(repo_name)}"
    lines = [what]
    meta = f"🏷️ *Type:* {escape(kind)}"
    if previous:
        meta += f" | *Previous:* `{code(previous, 100)}`"
    lines.append(meta)
    where = "📌 "
    if get("BRANCH"):
        where += f"*Branch:* `{code(get('BRANCH'), 200)}` | "
    where += f"*Commit:* `{get('SHA')[:7]}`"
    lines.append(where)
    text = "\n".join(clip(line, LINE_LIMIT) for line in lines)

    # Notifications and screen readers show the fallback; Slack parses it too.
    # Names the repository when it is not the product, so two repositories
    # announcing the same product and version do not preview alike.
    fallback = f"{RELEASE_MARK} {TITLE}: {product} {tag}" + (f" ({repo_name})" if distinct_repo else "")
    fallback = escape(clip(fallback, 300))

    # Link buttons; a url button needs no interactivity on the Slack app.
    # Tags go into URLs percent-safe: semver tags hold no reserved characters,
    # and an odd one only breaks its own link.
    actions = []
    if release_url:
        actions.append({"type": "button", "text": "📦 View release", "url": release_url})
    if get("RUN_URL"):
        actions.append({"type": "button", "text": "🔍 View run", "url": get("RUN_URL")})
    if repo and tag and previous:
        actions.append({"type": "button", "text": "🔀 Compare",
                        "url": f"{server}/{repo}/compare/{quote(previous, safe='')}...{quote(tag, safe='')}"})
    # Only when the caller says an approval gate follows (the tier train):
    # the run page is where GitHub asks for it.
    if get("APPROVAL_URL"):
        actions.append({"type": "button", "text": "✅ Approve action", "url": get("APPROVAL_URL")})

    # Only a legacy attachment draws the colour bar. The actor leads as its
    # author header; Slack always draws a footer under an attachment with an
    # author, repeating the author when there is none, so the footer names the
    # workflow, as slack-run-summary's does.
    attachment = {"color": get("COLOR") or "#36a64f", "fallback": fallback,
                  "title": f"{RELEASE_MARK} {TITLE}", "text": text, "mrkdwn_in": ["text"]}
    if release_url:
        attachment["title_link"] = release_url
    actor = get("ACTOR")
    if actor:
        attachment["author_name"] = escape(actor)
        attachment["author_link"] = f"{server}/{actor}"
        attachment["author_icon"] = f"{server}/{actor}.png?size=32"
    attachment["footer"] = f"Workflow: {escape(workflow)}"
    if actions:
        attachment["actions"] = actions
    payload = {}
    # Overrides a webhook made by a Slack app ignores; legacy webhooks honour
    # them, as they did under rtCamp/action-slack-notify.
    if get("CHANNEL"):
        payload["channel"] = get("CHANNEL")
    if get("ICON_EMOJI"):
        payload["icon_emoji"] = get("ICON_EMOJI")
    payload["attachments"] = [attachment]
    return payload, previous


def load_releases(path):
    if not path:
        return []
    try:
        with open(path, encoding="utf-8") as handle:
            doc = json.load(handle)
    except (OSError, ValueError):
        return []
    return doc if isinstance(doc, list) else []


def main():
    payload, previous = render(load_releases(sys.argv[1] if len(sys.argv) > 1 else ""))
    json.dump(payload, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.write(f"previous-tag={previous}\n")


if __name__ == "__main__":
    main()
