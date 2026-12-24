<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>slack-issue-card</h1></td>
  </tr>
</table>

Opens a task card for a GitHub issue by holding Severino's normal conversation in a Slack thread, with the priority and the classification the author chose in the issue form. With `kind: dependabot-pr` it opens the card of a Dependabot pull request instead, see [Kind `dependabot-pr`](#kind-dependabot-pr).

```
@Severino pr-validation: size guard ignores the label #1259       ← root message (#1259 links to the issue)
Opened by dev                                                     ← links to github.com/dev
  ├─ Severino: qual a prioridade desta tarefa? …
  ├─ @Severino high
  ├─ Severino: Tarefa criada ✅ • MAP-1234 …                      ← card-key, card-url
  ├─ @Severino label security                                     ← only with a classification
  ├─ Severino: MAP-1234 classificada como `security`.
  └─ @Noro faça a triagem desta issue de `LerianStudio/example` e passe ao agente do domínio: https://github.com/…/issues/1259 (MAP-1234)   ← only with an agent
```

1. **Root message.** Two lines of Slack mrkdwn, posted with link unfurling off:

   ```
   <@SEVERINO> <title> <<issue url>|#<number>>
   Opened by <https://github.com/<author>|<author>>
   ```

   For example `<@U0SEVERINO> docs(routine): mention the issue card in the routine summary <https://github.com/LerianStudio/shared-workflows-public/issues/123|#123>` and `Opened by <https://github.com/bedatty|bedatty>`, which Slack shows as the title followed by a `#123` link, and `Opened by bedatty` with a link to the profile. The mention is Severino's task creation path: the whole text after it becomes the card description, and Severino writes a title of up to 60 characters from it, which is why the issue title comes first.
2. **Priority.** The action polls the thread (`conversations.replies`, every 3 s) until Severino asks for the priority (its text contains `prioridade`, or `priority`), then replies `@Severino <priority>`.
3. **Card.** It waits for `Tarefa criada` (or a `MAP-n` link) and reads the card key and URL.
4. **Classification.** With a classification, it replies `@Severino label <classification>` and waits for `classificada como <classification>`. Without one, the card keeps Severino's `needs-classification`.
5. **Triage agent.** With `agent`, it tags the agent in the thread right after Severino's last answer (the `classificada como` confirmation, or `Tarefa criada` when step 4 is skipped): ``@<agent> faça a triagem desta issue de `<owner/repo>` e passe ao agente do domínio: <issue url> (<MAP-n>)``, where `<owner/repo>` is the `repository` input and `<MAP-n>` the card key (the `card-key` output); without a card key the parenthesis is left out. No answer is awaited. Without `agent`, it logs a line and stops after Severino's last answer. The agent is normally Noro, the DevOps orchestrator, which picks the domain agent by repository and hands the card over; a repository can also name its domain agent directly. It is a Slack app, so it must accept mentions from other bots.

Priority and classification come from the issue form, as the `### Priority` and `### Classification` sections GitHub writes into the body (`_No response_` counts as unanswered). Every issue form writes `### Priority`, `### Classification` and `### Checklist` one after the other, so the action reads the run followed by `### Additional Context` or by the end of the body (the forms' layout) and ignores the same headings pasted elsewhere, inside or outside fenced code. Without such a run, the first Priority, Classification and Checklist run counts. A body with no run at all uses the first section with a valid value, unless the `priority` and `classification` inputs are set. A missing or unknown priority falls back to `medium`. A missing or unknown classification skips step 4. The classification labels are Severino's: `operational-excellence`, `security`, `reliability`, `performance-efficiency`, `cost-optimization`, `sustainability`.

- **Why a bot token and not a webhook:** Severino does not handle incoming-webhook posts (their events carry no `user`) and ignores its own messages. The token must belong to a different Slack app, Hob-bot here.
- **Errors:**
  - The step fails when Slack refuses a post or a thread read.
  - It fails when Severino gives a final answer other than the one awaited, naming the step it was waiting for. The answer itself is not copied to the log: it can name people, and the job log of a public repository is public, so it stays in the Slack thread. These are its `:error-win:` and `❌` replies: channel not mapped to a team, author not in Lerian Map, `Could not retrieve user email`, `Nenhuma tarefa pendente…`, `Tarefa não encontrada`, `Label inválida`, `Desculpe…`. Its help text counts too.
  - It fails when a wait passes `wait-seconds`, naming the step that stalled.
  - Every failure prints the root `message-ts`, so a person can finish in the thread.
  - A rate-limited read only waits longer.
- **Author:** a GitHub login links to `https://github.com/<login>`. A bot author links to its app page: `app/<slug>` (as `gh` prints it) and `<slug>[bot]` (as the API does) both link to `https://github.com/apps/<slug>`, with the login as given for the label. Any other shape is shown as escaped plain text with no link. So is a login shaped like a task key (`MAP-9`), because `<url|MAP-9>` in a bot's message is the reference Severino binds a thread to.
- **Title:** whitespace is collapsed and the title is cut at 200 characters; only the title is cut, and the `#<number>` link after it is always whole. `&`, `<` and `>` are escaped, so an issue title cannot mention `@channel` or hide a link. Text that Severino would read as something else is rewritten, readably:
  - `helm chart pr review` becomes `helm chart PR-review`. The original phrase sends a mention to Severino's Helm-review handler.
  - `[KEY-n]` becomes `(KEY-n)`, `/browse/KEY-n` becomes `/browse/ KEY-n` and `/tarefas/n` becomes `/tarefas/ n`. Otherwise Severino would take the thread for an existing task's.
  - A title starting with `label ` or `assign` (after any `@word`) gets the prefix `Issue: `. Severino reads such a message as a thread command and refuses it outside a task thread, so no card would be created.
- **Channel name:** a `#channel` is looked up among the channels the bot can see before anything is posted. The step fails with the missing scopes named when the token lacks `channels:read` and `groups:read`, and with a hint to `/invite` the bot when no channel has that name (it does not exist, is archived, or is private and the bot is not a member).
- **Agent name:** an `@name` is looked up in `users.list` (paginated, rate limits waited out like the channel list) before anything is posted, matching case-insensitively the handle, the display name or the real name, bot users included and deleted users skipped. A handle match wins; a display or real name must point to a single user. The step fails, with nothing posted, when the token lacks `users:read` (named in the error), when no user has that name, or when the name is ambiguous. A user id (`U…`/`W…`) is used as is.
- **Dry run:** prints the resolved priority and classification and the messages it would send, the agent tag included, and calls nothing, not even the channel or agent lookup. The card does not exist yet, so the tag shows the placeholder `(MAP-?)` for the card key, and a `@name` is shown unresolved. The token, the channel and `task-bot-user-id` may be empty; without the task bot's id the mentions show `<@TASKBOT>`.

Every value reaches `post_issue_card.py` through `env:`, never through `run:`.

## Kind `dependabot-pr`

`kind: dependabot-pr` opens the card of a pull request Dependabot opened, in the same conversation (root message, priority, `Tarefa criada`, label, agent tag). Three things differ, and nothing else does:

- **The body is never read.** A Dependabot body carries the upstream release notes, text someone else chose. The `### Priority` and `### Classification` sections are not parsed, whether the body comes from `issue-file`, from `issue-body` or from nowhere. Priority and classification come only from the `priority` and `classification` inputs; a missing priority is `medium`, and a missing classification skips the label step, so the card keeps `needs-classification`.
- **The root message** keeps its two lines, but the link label is `PR #<n>` instead of `#<n>`: `<@SEVERINO> <title> <<pull request url>|PR #<number>>`, then `Opened by <https://github.com/apps/dependabot|dependabot[bot]>`. Every escaping and rewrite rule of the issue kind applies to the title.
- **The agent tag** reads ``@<agent> faça a triagem deste PR do Dependabot de `<owner/repo>` e passe ao agente do domínio: <pull request url> (<MAP-n>)``, with the same rules for the card key and for a `@name`.

The file given in `issue-file` needs `title`, `html_url` and `user.login` (or `author`); a body in it is ignored. With `task-bot-user-id` empty, the posts mention Severino's own id: a run Dependabot triggers sees only Dependabot secrets, and a Slack user id is not a secret. Any `kind` other than `issue` and `dependabot-pr` fails with `::error::kind must be one of issue, dependabot-pr.` before any file is read or any Slack call is made. The value reaches the script through `env:` like every other. The reusable workflow around it is [`dependabot-card.yml`](../../../docs/dependabot-card.md).

## Slack app

The bot of `slack-token` (Hob-bot) needs these scopes:

| Scope | Why |
|-------|-----|
| `chat:write` | Post the root message and the thread replies |
| `channels:history` | Read Severino's answers in a public channel |
| `groups:history` | Read Severino's answers in a private channel |
| `channels:read` | Resolve a public channel's name (`#channel`) to its id. Needed only when the channel is given by name |
| `groups:read` | Resolve a private channel's name (`#channel`) to its id. Needed only when the channel is given by name |
| `users:read` | Resolve the agent's name (`@name`) to its user id. Needed only when the agent is given by name |

The bot must be a member of the channel, and so must Severino. Adding a scope takes a reinstall of the app before the token carries it.

## Inputs

| Input | Description | Required | Default |
|-------|-------------|----------|---------|
| `slack-token` | Bot token with the scopes above, member of the channel. Not Severino's own token | Yes | — |
| `channel` | Slack channel: its name (`#channel`) or its id. A name is resolved to the id before the first post (`conversations.list`, public and private channels, archived ones excluded), which needs `channels:read` and `groups:read`; a private channel is found only when the bot was invited to it. An id is used as is | Yes | — |
| `issue-number` | Issue number | Yes | — |
| `issue-file` | Path to a runner-local JSON file with the issue: `title`, `html_url`, `author` (or `user.login`) and `body`, e.g. the issue object of the event or of `gh api`, saved under `$RUNNER_TEMP`. The run log prints every input and the step's env, never a file's content, so this keeps the author's login and the body (with anything pasted into it) out of the log. When set, it wins over the four inputs below | No (one of it or the four below) | `''` |
| `issue-title` | Deprecated, use `issue-file`. Issue title, cut at 200 characters | No | `''` |
| `issue-url` | Deprecated, use `issue-file`. Issue URL (`https://`) | No | `''` |
| `issue-author` | Deprecated, use `issue-file`: the log prints it. Login of the issue author | No | `''` |
| `repository` | Repository of the issue (`owner/name`) | Yes | — |
| `issue-body` | Deprecated, use `issue-file`: the log prints it. Issue body, read for the `### Priority` and `### Classification` form sections | No | `''` |
| `priority` | `low`, `medium`, `high` or `urgent`. Empty reads the form, then falls back to `medium` | No | `''` |
| `classification` | One of Severino's labels. Empty reads the form; none leaves `needs-classification` | No | `''` |
| `agent` | The agent tagged in the thread after Severino's last answer to triage and hand over the issue, e.g. the DevOps orchestrator `@noro`: its name (`@name`, resolved with `users.list`, which needs `users:read`) or its user id (`U…`/`W…`, used as is). Empty tags nobody | No | `''` |
| `kind` | What the card is for: `issue` or `dependabot-pr`, see [Kind `dependabot-pr`](#kind-dependabot-pr). Any other value fails before anything is read or posted | No | `issue` |
| `task-bot-user-id` | Slack user id of Severino, e.g. the organization secret `SLACK_BOT_SEVERINO`. Needed to post; a dry run without it shows `<@TASKBOT>`. With `kind: dependabot-pr`, empty means Severino's own id | No | `''` |
| `wait-seconds` | How long each wait for Severino lasts before failing | No | `60` |
| `dry-run` | Print the plan instead of posting; the root message shows a placeholder instead of the author | No | `false` |

## Outputs

| Output | Description |
|--------|-------------|
| `message-ts` | Timestamp of the root message; empty on a dry run or when it was not posted |
| `card-key` | Key of the card Severino created (`MAP-n`); empty when none was confirmed |
| `card-url` | URL of the card; empty when the confirmation carried no link |

## Usage as composite step

```yaml
on:
  issues:
    types: [opened]

permissions:
  contents: read

jobs:
  card:
    # In a public repository anyone can open an issue, and the issues event
    # runs with the repository's secrets: post only for people of the
    # organization and the repository's collaborators, never for bots.
    if: >-
      github.event.issue.user.type != 'Bot'
      && contains(fromJSON('["MEMBER","OWNER","COLLABORATOR"]'), github.event.issue.author_association)
    runs-on: ${{ (github.event.repository.visibility == 'public' && vars.PUBLIC_RUNNERS) || (github.event.repository.visibility != 'public' && vars.LIGHT_RUNNERS) || vars.GENERAL_RUNNERS || vars.FALLBACK_RUNNERS }}
    timeout-minutes: 5
    permissions:
      contents: read
    steps:
      # The issue goes to the composite as a file, so the run log, which prints
      # every input, carries neither the author nor the body.
      - name: Save the issue
        id: issue
        run: |
          jq '.issue' "$GITHUB_EVENT_PATH" > "$RUNNER_TEMP/issue.json"
          echo "file=$RUNNER_TEMP/issue.json" >> "$GITHUB_OUTPUT"

      - name: Open the task card
        uses: LerianStudio/shared-workflows-public/src/notify/slack-issue-card@tier-1
        with:
          slack-token: ${{ secrets.HOB_BOT_SLACK_TOKEN }}
          task-bot-user-id: ${{ secrets.SLACK_BOT_SEVERINO }}
          channel: ${{ vars.HOB_BOT_ISSUE_CARD_CHANNEL }}
          issue-number: ${{ github.event.issue.number }}
          issue-file: ${{ steps.issue.outputs.file }}
          repository: ${{ github.repository }}
          agent: ${{ vars.HOB_BOT_ISSUE_CARD_AGENT }}   # "@noro", or a user id; empty tags nobody
```

## Usage through its reusable workflow

The `issue-card` routine of [`routine.yml`](../../../.github/workflows/routine.yml) runs this composite: it reads the issue with the run's token, skips issues opened by bots, and posts only issues whose author is a member or owner of the organization or a collaborator of the repository (`author_association` `MEMBER`, `OWNER` or `COLLABORATOR`); any other issue ends with a `::notice::` and nothing posted. It runs only when the caller passes `routine: issue-card`, never as part of `all`, so a schedule or a push never posts a card. Without the secrets `HOB_BOT_SLACK_TOKEN` and `SLACK_BOT_SEVERINO` or the input `issue_card_channel` it prints a `::notice::` and succeeds; a dry run still prints the messages. See [`docs/routine.md`](../../../docs/routine.md#issue-card).

This repository calls it from [`self-routine.yml`](../../../.github/workflows/self-routine.yml) on every issue opened here, with the variable `HOB_BOT_ISSUE_CARD_CHANNEL` as the channel and the variable `HOB_BOT_ISSUE_CARD_AGENT` as the agent (routine input `issue_card_agent`), normally `@noro`, the DevOps orchestrator, which picks the domain agent by repository. A repository variable overrides an organization variable of the same name, so a repository can still name its agent directly. Its issue forms carry the `Priority` and `Classification` dropdowns. A manual run takes `routine: issue-card`, `issue_number` and `dry_run` (default `true`), and applies the same author rule, read from the issue through the API:

```yaml
# Actions → Self — Repository Routines → Run workflow
routine: issue-card
issue_number: 1259
dry_run: true
```

## Required permissions

The composite calls only Slack. Reading the issue, as the routine does, takes:

```yaml
permissions:
  contents: read
  issues: read
```

## Tests

`python3 src/notify/slack-issue-card/test.py` runs the conversation against a fake Slack thread with a scripted Severino and a fake clock. It covers:

- the happy path with a label, and the label step skipped without a classification
- the priority fallback, and explicit inputs over the form
- form parsing on bodies in the forms' field order, including `_No response_`; a fenced snippet pasted into a `render:` field, a fence opened in a list item, and `### Priority` or `### Classification` headings pasted before or after the dropdowns, none of which change the form's values; and the first valid section when the body has no Priority, Classification and Checklist run
- Severino's errors and other final replies (the error names the step, never Severino's text), a timeout at each wait, rate-limited and refused reads
- messages from other users or older than the last post, which are ignored
- Portuguese and English priority prompts
- reading the card key and URL
- resolving a `#channel` name, with pagination, a missing scope and a channel not found; an id passed through untouched
- the agent tag: its text with the repository and the card key (and without the parenthesis when the key is missing), after `classificada como`, or after `Tarefa criada` without a classification, and none without an agent; an id used without listing, a bot user's `@name` resolved across pages before posting, an unknown or ambiguous name and a missing `users:read` failing before posting
- the two-line root message (the issue and author links, the example above), with unfurling off; the author link for logins, bots and other shapes; a long title cut without cutting the link
- dry run (with a placeholder when the task bot's id is not set), the 200-character cut, escaping, and rewriting of the Helm phrase, task references and titles Severino reads as commands
- kind `dependabot-pr`: the PR link label, the body ignored (in the environment and in the file), priority and classification only from the inputs, Severino's id as the default, the agent tag, the dry run, an invalid kind failing before any call, and the issue kind's strings unchanged
- the [`dependabot-card.yml`](../../../docs/dependabot-card.md) workflow: its contract, permissions, no third-party action or checkout, and its resolve step run against a fake `gh` (the author, id, type, state, head and base gate, the card file without the body, and the priority from the input, the base branch or the last `updated-dependencies` block with nothing of the message in the log), its deprecation header, and a token warning that points to the sweep instead of a Dependabot secret
- the dependabot-card routine: the `pr_numbers` parser (junk, duplicates, more than 20, more than 9 digits, 0), the serial matrix wiring, the author and `opened` gates, the single explicit secret, the self-routine mapping, and that `all` never runs the card; the routine is deprecated and still tested as it was, with `routine.yml` still calling `dependabot-card.yml@v1` and never `dependabot-card-sweep.yml`, and `self-routine.yml` offering no `dependabot-card` option, no `pr_numbers` input and no `dependabot_card_*` mappings, every secret also gated off `dependabot/` branches
- the [`dependabot-card-sweep.yml`](../../../docs/dependabot-card-sweep.md) workflow and its self caller: the contract and defaults matching the composite's, the mapping to the composite, permissions, runner, timeout and concurrency, no third-party action or checkout, the configuration check run in bash (event and ref, channel, token, agent, and the reviewer and the alert on a dry run and on a real run, with no value printed), and the caller's dispatch inputs, default-branch gate, local call and named secret
- the composite passing values only through `env:`, and the issue forms offering exactly the values the script accepts
- the routine's author gate: the `issue_card` job's `if:` on the issues event, and its resolve step run against a fake `gh` (the issue event, a manual run with each `author_association`, a bad issue number), which never puts issue text in `run:`
