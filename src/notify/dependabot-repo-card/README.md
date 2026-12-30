<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>dependabot-repo-card</h1></td>
  </tr>
</table>

One sweep of the Dependabot repository card: a single Slack thread per repository, kept in step with the repository's open Dependabot pull requests. Hob-bot opens the card through Severino's normal conversation, lists the ready pull requests in it, hands them to the triage agent in batches, adds a line when a pull request is merged, closed or reopened, and asks Severino to close the card when no pull request is left.

> Run it through the reusable workflow [`dependabot-card-sweep.yml`](../../../docs/dependabot-card-sweep.md), which checks the event, the ref and the configuration first; see [Usage through its reusable workflow](#usage-through-its-reusable-workflow). A hand-written caller, below, works too, with `dry-run: true` first.

The repository is always `GITHUB_REPOSITORY`, never an input. The repository is public, so the log prints only actions, PR numbers and counts: no Slack text, no title, no name, no token.

## What one sweep does

1. **Reads GitHub** (REST, the `github-token`): the open pull requests, kept only when the author is `dependabot[bot]` (id `49699333`, type `Bot`) and head and base are this repository; the Dependabot pull requests closed within `closed-lookback-hours`; for a card member that is no longer open, the pull request, its comments (`Superseded by #M.` from Dependabot, whole body) and its close event. The head commit message is read for the priority only, never printed. Titles, bodies and release notes are never read. A GitHub error in the collect phase fails the run before the first Slack write; one in a card's re-plan or in the open-list re-read before an end stops only that card (warning, exit code 1). A comment or event list that fills its page cap for a member that just closed is not an error: it logs a count-free warning and the close line is plain. The closed list (any author) may also overflow its page cap, because outsiders can comment on closed PRs: the sweep keeps the Dependabot PRs read so far, logs a count-free warning and reads the Slack history for its whole `history-days` window; the open list stays a hard cap. Severino's four emoji matchers (task created, assigned, help, done summary) accept the Unicode and the colon form (`:white_check_mark:`, `:bust_in_silhouette:`, `:robot_face:`, `:memo:`), since Slack may return either; read a `Tarefa criada` back with `conversations.replies` in the #severino-bot-test pre-flight to confirm. A member already recorded closed is read through its pull request only; with no open and no recently closed pull request it still reads Slack (a card whose last close left `closed-lookback-hours` must still end), but only back to the first repository card older than a day or to the start of `history-days`, whichever comes first, without the page-cap warnings, and posts nothing when there is nothing to do. In this quiet mode the scan stops at the `history-days` window start, so a card whose root is older than that may not be found; the next sweep with a Dependabot pull request finds it again, and it ends there when no pull request is open, otherwise the new pull request joins it (one live card per repository).
2. **Reads Slack**: Hob-bot's own id (`auth.test`), the ids behind an @name agent or reviewer (`users.list`) and an @handle alert (`usergroups.list`), only when given by name, the channel, the channel history newest first (paged without a date limit when a Dependabot pull request anchors the scan: inside `history-days` every card root is kept, past it only this repository's new-format roots, so a live card older than the window is still found; with no open and no recently closed pull request the scan stops at the `history-days` window start instead, see step 1; it stops once the two newest repository cards are seen after the oldest relevant pull request minus 24 hours, so that a card a person ended can be read for re-adoption, or past the window once one is seen; 50 pages is a cap that warns) and every card thread with a cursor. A thread longer than the same 50-page cap fails only its own card: an ended card is dropped, a live one is skipped (its pull requests count as placed, nothing is planned for it, and it counts in `cards-failed`, so the run exits 1 after the other cards are done). While that live card is a repository card, no new card opens, so new pull requests wait without a card. Only the pull requests in the card's first message count as placed; ones that joined in replies past the cap do not. No Slack alert is sent: the red run is the only signal, and a person unblocks the repository by ending the card through Severino (terminal reaction) or by deleting its first message. A card counts as ended when Severino's text (a move to DONE or CANCELED, a done summary) or its terminal reaction says so, unless a later move of Severino reopened it (for example a `start` after a cancel); a deletion is final. Whether a flooded thread is ended is judged from the root's reactions only: a card that Severino ended in text but whose terminal reaction failed, and whose thread is then flooded, stays live and blocked until a person ends it or deletes its first message (reading the newest page would mean walking every page of a flooded thread, since replies come oldest first).
3. **Plans** (a pure function, see `sweep.py`): which cards to resume, update, tag, end or open.
4. **Executes** card by card (legacy per-PR cards first, then the repository card), 2 seconds between posts, each wait for Severino bounded at 60 seconds. A card stops at its first failure and the next sweep resumes it. The run ends with exit code 1 when a card stopped. Before closing a card it reads the open pull requests again, and skips the close when one is open. A card that Severino has not confirmed and labelled is recovered like a new card: the step (priority answer, `convert to task`, or the label; a priority answer that Severino answers with its help text is followed by the convert in the same sweep, unless someone else mentioned Severino before that help, since then the help was for them and the wait goes on; a convert planned by the resume that Severino answers with "aguardando prioridade" is followed by the priority answer in the same sweep, but a convert that followed a help stops the card instead, because the first create may still be running, and so does one when a person mentioned Severino after the plan read, because their priority answer may be creating the task; the next sweep answers after the resend gap, or posts the create alert when that stop came on the third attempt) with a bounded wait for Severino's answer after each, then the card's update and first tag in the same sweep. Each card after the first, and the first too when its step talks to Severino on a card Severino has not confirmed and labelled, is planned again from the first read plus a fresh read of that card's own thread and of its members, not from a new full read; the wait for Severino's answer polls from the older of the plan read's newest message and Hob-bot's post, so a mention or a help that landed between the two still counts; commit messages are read once per head commit.

The card follows the sequence Severino expects:

```
@Severino PRs do Dependabot em `owner/repo`: PR #139, PR #140     ← first message (links)
Card do repositório: …
  ├─ Severino: qual a prioridade desta tarefa? …
  ├─ @Severino high
  ├─ Severino: Tarefa criada ✅ • MAP-n …
  ├─ @Severino label security
  ├─ Severino: MAP-n classificada como `security`.
  ├─ <lines: entrou neste card, mergeado, fechado sem merge, reaberto>
  └─ @Noro faça a triagem destes PRs do Dependabot de `owner/repo` …
```

The priority follows a fixed rule: a base branch other than `version-updates-branch` is a security update (`high`); otherwise only the last strict `updated-dependencies:` block of the head commit decides, `low` when every record is a non-major update and `medium` otherwise.

## Slack app

The bot of `slack-token` (Hob-bot) needs:

| Scope | Why |
|-------|-----|
| `chat:write` | Post the card and its messages |
| `channels:history` | Read the card threads in a public channel |
| `groups:history` | Read the card threads in a private channel |
| `channels:read`, `groups:read` | Resolve a `#channel` name. Only when the channel is given by name |
| `users:read` | Resolve an `@name` agent or reviewer. Only when given by name |
| `usergroups:read` | Resolve an `@handle` alert group. Only when given by handle |

The bot must be a member of the channel, and so must Severino.

## Inputs

| Input | Description | Required | Default |
|-------|-------------|----------|---------|
| `slack-token` | Hob-bot's token with the scopes above. Not Severino's own token | Yes | — |
| `github-token` | Token that reads pull requests, issue comments and issue events | Yes | — |
| `channel` | Channel id (`C...`) or `#name`. An id avoids the `conversations.list` lookup on every sweep, idle ones included | Yes | — |
| `agent` | Triage agent (Noro): user id (preferred; avoids the `users.list` lookup on every sweep, idle ones included) or `@name`, matched by its exact Slack handle only | Yes | — |
| `reviewer` | Reviewer agent (Sarah): user id (preferred; avoids the `users.list` lookup on every sweep, idle ones included) or `@name`, matched by its exact Slack handle only. Empty turns retries and the watchdog off | No | `''` |
| `alert` | User group for alerts, without `<!subteam^>`: its id (`S...`, preferred: it avoids the `usergroups.list` lookup on every sweep, idle ones included) or its `@handle`, matched by its exact Slack handle only. Empty posts no alert | No | `''` |
| `task-bot-user-id` | Severino's Slack user id (not a secret) | No | `U09L0EGCAGJ` |
| `version-updates-branch` | Branch of Dependabot version updates; another base means a security update. Empty never marks `high` | No | `''` |
| `classification` | Label sent to Severino for every card | No | `security` |
| `batch-max` | Most pull requests per hand-off (1 to 20) | No | `5` |
| `quiet-minutes` | Minutes without a new pull request before the unplaced ones are ready, and after the last close before the card ends (0 to 1440; `0` does not wait) | No | `20` |
| `busy-hours` | Hours a hand-off keeps the card busy before a retry (1 to 72) | No | `2` |
| `closed-lookback-hours` | How far back closed pull requests are read (1 to 720) | No | `72` |
| `history-days` | Days of channel history in which legacy cards and re-adoption are read (1 to 365). With no open and no recently closed pull request the scan stops at the window start, so a card whose root is older may not be found; the next sweep with a Dependabot pull request finds it again, and it ends there when no pull request is open, otherwise the new pull request joins it | No | `90` |
| `only-prs` | Test runs: comma-separated pull request numbers (up to 20, digits only, e.g. `142` or `121,142`). Only these unplaced pull requests may open or join a card in this run; the others stay out until a run without it. Empty: every ready pull request | No | `''` |
| `dry-run` | `true` reads and prints the plan (types and PR numbers only) and posts nothing | No | `false` |

Every input reaches `sweep.py` through `env:`, never through `run:`. An invalid value fails before any call.

## Outputs

| Output | Description |
|--------|-------------|
| `acted` | `true` when at least one message was posted; `false` on a dry run or with nothing to do. Use it to skip later steps |
| `posts` | Number of messages posted |
| `cards-opened` | Number of new cards opened |
| `cards-failed` | Number of cards that stopped at a failure |
| `planned-actions` | Number of actions planned, on a dry run too |

## Usage as composite step

```yaml
on:
  workflow_dispatch:
  # schedule:
  #   - cron: "7 * * * *"   # hourly, once the dry run looks right; a rarer one delays retries, alerts and new pull requests

permissions:
  contents: read
  pull-requests: read
  issues: read

jobs:
  sweep:
    if: github.event_name == 'schedule' || github.ref == format('refs/heads/{0}', github.event.repository.default_branch)
    runs-on: ${{ (github.event.repository.visibility == 'public' && vars.PUBLIC_RUNNERS) || (github.event.repository.visibility != 'public' && vars.LIGHT_RUNNERS) || vars.GENERAL_RUNNERS || vars.FALLBACK_RUNNERS }}
    concurrency:
      group: dependabot-card-${{ github.repository }}
      cancel-in-progress: false
      queue: max
    steps:
      - name: Sweep the Dependabot repository card
        uses: LerianStudio/shared-workflows-public/src/notify/dependabot-repo-card@tier-1
        with:
          slack-token: ${{ secrets.HOB_BOT_SLACK_TOKEN }}
          github-token: ${{ github.token }}
          channel: ${{ vars.HOB_BOT_DEPENDABOT_CARD_CHANNEL }}
          agent: ${{ vars.HOB_BOT_DEPENDABOT_CARD_AGENT }}
          reviewer: ${{ vars.HOB_BOT_DEPENDABOT_CARD_REVIEWER }}
          alert: ${{ vars.HOB_BOT_DEPENDABOT_CARD_ALERT }}
          dry-run: "true"
```

A pull request branch can be tried the same way, with `@<branch>` in place of `@tier-1`. Run one sweep at a time per repository: keep the group `dependabot-card-${{ github.repository }}`, the one the reusable workflow uses, so a hand-written caller and the reusable workflow never sweep the same repository at once; the plan is idempotent, but two simultaneous sweeps can race on a post.

## Usage through its reusable workflow

[`dependabot-card-sweep.yml`](../../../docs/dependabot-card-sweep.md) runs this composite after it checks the event and the ref (a `schedule`, or a push or a manual run from the default branch) and the configuration (the channel, the token and the agent; the reviewer and the alert on a real run). Its job holds `contents`, `pull-requests` and `issues` read, and its concurrency group is `dependabot-card-<owner/repo>`. This repository calls it from [`self-dependabot-card.yml`](../../../.github/workflows/self-dependabot-card.yml), on every push to `main` and on Mondays at 14:07 UTC, posting for real, or on a manual run with `dry_run` defaulting to `true`:

```bash
gh workflow run self-dependabot-card.yml --ref main -f dry_run=true
```


## Required permissions

```yaml
permissions:
  contents: read        # the head commit message, for the priority
  pull-requests: read
  issues: read          # comments and events of a closed pull request
```

## Tests

`python3 -I src/notify/dependabot-repo-card/test.py` runs without network. It covers the texts, the priority rule, the thread parser, the plan (idempotence, resume after a crash, the hand-off gate, the end rule, re-adoption, legacy cards, Severino echoing other people's text, lost priority answers and converts, label retries, the history stop rule and thread paging) and the collect and execute layers against a fake GitHub and a fake Slack with a scripted Severino and a fake clock: pagination, the author, head and base filters, the supersede detection, a GitHub error before any Slack write, empty lists posting nothing, a dry run that posts nothing and prints no Slack text, a failure that stops one card only, and bounded waits.

## Message length

Every text the sweep posts stays under Slack's 4,000 characters (the limit is 3,800 here). The first message lists as many ready pull requests as fit, highest priority first, which is about 45 for a repository of this name length; the rest join through the normal join path (the same sweep when they are ready, otherwise a later one, after the quiet window). A long update is posted in several messages cut at line boundaries, with the end line in the last. A watchdog alert names as many stuck pull requests as fit and the next sweep names the rest.
