<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>slack-release</h1></td>
  </tr>
</table>

Announces a published release on Slack. The message has the look of [`slack-run-summary`](../slack-run-summary/README.md), the one the channels already read for PR and release runs, and is posted straight to the webhook:

```
┃ [avatar] *dev*                                       ← author header, links to the profile
┃ 🚀 *Midaz* released *v4.6.0* in *midaz*
┃ 🏷️ *Type:* stable | *Previous:* `v4.5.1`
┃ 📌 *Branch:* `main` | *Commit:* `bbc75ec`
┃ [avatar] Workflow: Release                           ← footer
┃ [📦 View release] [🔍 View run] [🔀 Compare]
```

- The **colour bar** is `color` (green by default); only a legacy attachment draws it.
- The **actor**'s avatar and bold name lead as the author header, linked to their GitHub profile. Slack always draws a footer under an attachment with an author, so the **footer** names the workflow (`Workflow: <name>`).
- **Type** is the tag's class, as `release-notification.yml` filters on it: `v1.2.3` → `stable`, `v1.2.3-beta.4` → `beta`, any other pre-release identifier becomes its type, a tag that is not semver is `unknown`.
- **Previous** is `previous-tag`, or else the published release created right before this one, read from the repository's releases. A stable tag follows the previous **stable** one, so Compare spans the whole version and not just the last release candidate; a pre-release follows whichever release came before it. Drafts are ignored. With none found, the Previous part and the Compare button are left out.
- **Commit** is the commit the tag points to; when it cannot be read, the run's commit.
- **Buttons** — View release, View run, and Compare (`<previous>...<tag>`) when there is a previous tag; link buttons, which need no interactivity on the Slack app.

Every value reaches the renderer through the environment and is escaped, so a product name or a branch cannot inject a mention or a link. The action never fails its step on Slack's account: a refused message is a `::warning`, a missing webhook skips silently. Listing the releases or reading the tag commit can fail too; the message then goes without the parts they feed.

`channel` and `icon-emoji` go into the payload as overrides. Only a legacy incoming webhook honours them; a webhook created by a Slack app always posts to its own channel with its own icon, as it did under `rtCamp/action-slack-notify`.

## Inputs

| Input | Description | Required | Default |
|---|---|:---:|---|
| `webhook-url` | Slack webhook URL. Empty skips silently | Yes | — |
| `channel` | Slack channel name (legacy webhooks only) | Yes | — |
| `product-name` | Product name displayed in the notification title | Yes | — |
| `release-tag` | Release tag (e.g. `v1.2.3`) | Yes | — |
| `previous-tag` | Tag compared against. Empty derives it from the releases | No | `''` |
| `github-token` | Token that can read the repository's releases and tags | No | `${{ github.token }}` |
| `workflow-name` | Name in the footer. Empty uses the running workflow's name | No | `''` |
| `color` | Sidebar color for the Slack message | No | `#36a64f` |
| `icon-emoji` | Emoji icon for the bot (legacy webhooks only) | No | `:rocket:` |
| `dry-run` | Print the message instead of sending it | No | `false` |

## Outputs

| Output | Description |
|---|---|
| `sent` | Whether Slack accepted the message (`true`/`false`) |
| `previous-tag` | Tag the release was compared against (empty when none was found) |

## Usage

### As a reusable workflow (recommended)

`release.yml` already calls it through its `announce_release` job — see [Release Announcement](../../../docs/release.md#release-announcement). A standalone caller:

```yaml
jobs:
  notify:
    uses: LerianStudio/shared-workflows-public/.github/workflows/release-notification.yml@tier-1
    with:
      product_name: "MyProduct"
      slack_channel: "releases"
    secrets:
      APP_ID: ${{ secrets.APP_ID }}
      APP_PRIVATE_KEY: ${{ secrets.APP_PRIVATE_KEY }}
      SLACK_WEBHOOK_URL: ${{ secrets.SLACK_WEBHOOK_URL }}
```

### As a composite action (inline step)

```yaml
jobs:
  notify:
    runs-on: ${{ vars.GENERAL_RUNNERS || vars.FALLBACK_RUNNERS }}
    permissions:
      contents: read
    steps:
      - uses: LerianStudio/shared-workflows-public/src/notify/slack-release@tier-1
        with:
          webhook-url: ${{ secrets.SLACK_WEBHOOK_URL }}
          channel: "releases"
          product-name: "MyProduct"
          release-tag: "v1.0.0"
```

### Dry run (preview only)

```yaml
- uses: LerianStudio/shared-workflows-public/src/notify/slack-release@develop
  with:
    webhook-url: ${{ secrets.SLACK_WEBHOOK_URL }}
    channel: "releases"
    product-name: "MyProduct"
    release-tag: "v1.0.0"
    dry-run: "true"
```

The rendered payload is printed; the webhook is never shown and nothing is sent.

## Permissions required

```yaml
permissions:
  contents: read   # list the releases and read the tag commit
```

## Example message

```json
{
  "channel": "releases",
  "icon_emoji": ":rocket:",
  "attachments": [
    {
      "color": "#36a64f",
      "fallback": "🚀 Midaz released v4.6.0 in midaz",
      "text": "🚀 *Midaz* released *v4.6.0* in *midaz*\n🏷️ *Type:* stable | *Previous:* `v4.5.1`\n📌 *Branch:* `main` | *Commit:* `bbc75ec`",
      "mrkdwn_in": ["text"],
      "author_name": "dev",
      "author_link": "https://github.com/dev",
      "author_icon": "https://github.com/dev.png?size=32",
      "footer": "Workflow: Release",
      "actions": [
        {"type": "button", "text": "📦 View release", "url": "https://github.com/LerianStudio/midaz/releases/tag/v4.6.0"},
        {"type": "button", "text": "🔍 View run", "url": "https://github.com/LerianStudio/midaz/actions/runs/1000"},
        {"type": "button", "text": "🔀 Compare", "url": "https://github.com/LerianStudio/midaz/compare/v4.5.1...v4.6.0"}
      ]
    }
  ]
}
```

## Tests

`python3 src/notify/slack-release/test.py` covers the tag classification, the previous-tag choice (stable after stable, pre-release after any, drafts ignored, first release), the layout, the buttons, escaping of the product name and branch, a missing or unreadable releases listing, and that no `run:` block interpolates an expression.
