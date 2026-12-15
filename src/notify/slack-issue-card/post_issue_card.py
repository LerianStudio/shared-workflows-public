#!/usr/bin/env python3
"""Turn a GitHub issue into a task card by talking to the task bot (Severino).

Usage: python3 post_issue_card.py

The conversation, all in one Slack thread:

  1. root message, mentioning the bot, which is Severino's task creation path
     (the title comes first: Severino writes the card title from this text):
       <@BOT> <title> <<url>|#<n>>
       Opened by <https://github.com/<author>|<author>>
  2. wait for the bot to ask for the priority, then reply  <@BOT> <priority>
  3. wait for "Tarefa criada" and read the card key and URL (<url|MAP-n>)
  4. with a classification: reply  <@BOT> label <classification>  and wait for
     "classificada como <classification>"
  5. with an agent (the DevOps orchestrator, which triages the issue and hands
     it to the domain agent): tag it in the thread, awaiting nothing:
       <@AGENT> faça a triagem desta issue de `<repository>` e passe ao agente do domínio: <url> (<MAP-n>)
     without " (<MAP-n>)" when the card key was not found.

A second kind, KIND=dependabot-pr, opens the card of a Dependabot pull request. Its conversation is the
same; three things differ. The body is never read or parsed (an update's body carries the upstream release
notes, text someone else chose), so priority and classification come only from PRIORITY and CLASSIFICATION
(a missing priority is medium, a missing classification skips step 4). The root message labels the link
"PR #<n>". And the agent is tagged with
     <@AGENT> faça a triagem deste PR do Dependabot de `<repository>` e passe ao agente do domínio: <url> (<MAP-n>)
The task bot's id defaults to Severino's, since a Dependabot run sees no organization secret but its own.
Any other KIND fails before anything is read or posted.

Priority and classification come from the issue form (the `### Priority` and
`### Classification` sections of the body) unless the inputs set them. A
missing or invalid priority falls back to medium; a missing or invalid
classification skips step 4 (the card keeps needs-classification).

Everything arrives through the environment, because the title, the body and
the author are text someone else chose and must never reach a shell as code.
The issue itself is best read from ISSUE_FILE, a runner-local JSON file: a
step's inputs and env are printed in the run log, a file's content is not, so
the author's login and the body stay out of the log. ISSUE_TITLE, ISSUE_URL,
ISSUE_AUTHOR and ISSUE_BODY still work for callers that pass them (deprecated):

  KIND              issue (default) | dependabot-pr

  ISSUE_FILE        JSON file with title, html_url, author (or user.login) and
                    body; when set it wins over the four variables below

  SLACK_TOKEN       bot token: chat:write, channels:history, groups:history
                    (users:read too when AGENT is a @name)
  CHANNEL           channel id (unused on a dry run)
  ISSUE_NUMBER, ISSUE_TITLE, ISSUE_URL, ISSUE_AUTHOR, REPOSITORY, ISSUE_BODY
  PRIORITY          low | medium | high | urgent, or empty to read the body
  CLASSIFICATION    one of CLASSIFICATIONS, or empty to read the body
  TASK_BOT_USER_ID  Slack user id of the task bot (a dry run without it shows TASKBOT)
  AGENT             agent tagged at the end to triage and hand over the issue
                    (e.g. @noro): a user id (U…/W…) or a @name resolved with
                    users.list; empty tags nobody
  WAIT_SECONDS      how long each wait for the bot lasts
  DRY_RUN           'true' prints the plan and calls nothing; the root message
                    shows a placeholder instead of the author
  GITHUB_OUTPUT     receives message-ts, card-key and card-url when set
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://slack.com/api/"
PRIORITIES = ("low", "medium", "high", "urgent")
# Severino's primary classification labels.
CLASSIFICATIONS = (
    "operational-excellence",
    "security",
    "reliability",
    "performance-efficiency",
    "cost-optimization",
    "sustainability",
)
DEFAULT_PRIORITY = "medium"
KINDS = ("issue", "dependabot-pr")
DEFAULT_KIND = "issue"
KIND_PR = "dependabot-pr"
# Severino's Slack user id, the task bot of kind dependabot-pr when TASK_BOT_USER_ID is empty: a Dependabot run
# sees no organization secret but its own Dependabot secrets, and a Slack user id is not a secret.
SEVERINO_USER_ID = "U09L0EGCAGJ"
# Shown in place of the task bot's user id on a dry run that was not given one.
DRY_RUN_BOT = "TASKBOT"
# Shown in place of the author's link on a dry run, so the run log never carries the author's login.
DRY_RUN_AUTHOR = "<the issue author, linked to their GitHub page>"
DRY_RUN_PR_AUTHOR = "<the pull request author, linked to their GitHub page>"
TITLE_MAX = 200
TIMEOUT = 30
POLL_SECONDS = 3
# How long each lookup (#channel, @agent) may wait out Slack rate limits (Retry-After) before giving up.
RATE_LIMIT_BUDGET = 120
USER_ID = re.compile(r"^[UW][A-Z0-9]+$")

PRIORITY_PROMPT = re.compile(r"prioridade|priority", re.IGNORECASE)
CREATED = re.compile(r"tarefa criada", re.IGNORECASE)
CARD_LINK = re.compile(r"<(https?://[^|>]+)\|(MAP-\d+)>")
CARD_KEY = re.compile(r"\bMAP-\d+\b")
# Severino's final answers that end the conversation without the step we wait
# for: its error
# marks, then the failures of the creation, priority and label paths, and the
# help text it sends when it misreads a reply.
BOT_ERROR = re.compile(
    r":error-win:|❌|label inv[aá]lida|desculpe|tive um problema|could not retrieve"
    r"|n[aã]o h[aá] usu[aá]rio correspondente|nenhuma tarefa|tarefa n[aã]o encontrada"
    r"|esta thread j[aá] tem uma tarefa|n[aã]o consegui|comandos do",
    re.IGNORECASE,
)

# Text in the root message that Severino reads as something else
# "helm chart pr review" anywhere in
# a mention goes to its Helm-review handler, and a task reference in a bot's
# message ([KEY-n], /browse/KEY-n, /tarefas/n) binds the thread to that task.
HELM_PHRASE = re.compile(r"(helm\s+chart\s+)pr\s+review", re.IGNORECASE)
BRACKET_KEY = re.compile(r"\[([A-Z]+-\d+)\]")
TASK_PATH = re.compile(r"/(browse|tarefas)/", re.IGNORECASE)
# Severino strips the mentions and reads a text starting with "label " or "assign" as a thread command
# refused outside a task thread. The title opens
# the root, so such a title gets a prefix; leading @words count, since Severino removes "@<its name>" too.
COMMAND_START = re.compile(r"^(?:@\w+\s*)*(?:label |assign)", re.IGNORECASE)
COMMAND_PREFIX = "Issue: "
# A level-3 heading line, the shape GitHub writes for every issue-form field (`### <label>`).
# Greedy, so a line of spaces does not backtrack; sections() strips the heading.
HEADING = re.compile(r"^###[ \t]+(.+)$", re.MULTILINE)
# Every issue form writes these three one after the other, and only Additional Context (or nothing) after them.
FORM_RUN = ("priority", "classification", "checklist")
FORM_TAIL = "additional context"
NO_RESPONSE = "_No response_"
# GitHub logins, and the two shapes a bot author takes (gh prints app/<slug>, the API <slug>[bot]); a bot's page
# is github.com/apps/<slug>. A login shaped like a task key (MAP-9) is not linked: <url|MAP-9> in a bot's message
# is the reference Severino's task lookup binds a thread to.
LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?$")
BOT_LOGIN = re.compile(r"^(?:app/([A-Za-z0-9-]+)|([A-Za-z0-9-]+)\[bot\])$")
TASK_KEY = re.compile(r"^[A-Z]+-\d+$")

# Replaced by the tests.
sleep = time.sleep
monotonic = time.monotonic


class CardError(Exception):
    """A failure the step reports with ::error:: and exit code 1.

    `outputs` carries what was already done (the root message-ts, the card),
    so a person can finish in the thread.
    """

    def __init__(self, message, outputs=None):
        super().__init__(message)
        self.outputs = outputs or {}


def http_post(method, token, params):
    """Call one Web API method (form-encoded) and return Slack's JSON answer.

    A transport failure becomes an `ok: false` answer, so the caller handles
    it like any error Slack itself returns.
    """
    req = urllib.request.Request(
        API + method,
        data=urllib.parse.urlencode(params).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 (fixed https URL)
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            retry_after = (exc.headers.get("Retry-After") or "").strip() if exc.headers else ""
            answer = {"ok": False, "error": "ratelimited"}
            if retry_after.isdigit():
                answer["retry_after"] = int(retry_after)
            return answer
        return {"ok": False, "error": f"http_{exc.code}"}
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return {"ok": False, "error": f"request_failed: {exc}"}


# ----------------- Text -----------------


def escape(text):
    """Escape Slack's control characters, so a title cannot mention or link."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def truncate(title, limit=TITLE_MAX):
    title = " ".join(title.split())
    if len(title) <= limit:
        return title
    return title[: limit - 1].rstrip() + "…"


def neutralise(text):
    """Keep issue text from triggering Severino's other handlers, readably:
    "helm chart PR-review", "(MAP-42)", "/browse/ MAP-1", "/tarefas/ 42"."""
    text = HELM_PHRASE.sub(lambda m: m.group(1) + "PR-review", text)
    text = BRACKET_KEY.sub(r"(\1)", text)
    return TASK_PATH.sub(lambda m: f"/{m.group(1)}/ ", text)


def author_link(author):
    """The author as a link to its GitHub page (github.com/apps/<slug> for a bot); plain, escaped text when the
    login has another shape or looks like a task key."""
    bot = BOT_LOGIN.match(author)
    if bot:
        return f"<https://github.com/apps/{bot.group(1) or bot.group(2)}|{author}>"
    if LOGIN.match(author) and not TASK_KEY.match(author):
        return f"<https://github.com/{author}|{author}>"
    return escape(neutralise(author))


def root_text(bot, author, title, number, url, kind=DEFAULT_KIND):
    """Two lines of mrkdwn: the mention, the title (Severino writes the card title from it, so it comes first) and
    a link to the issue labelled #<n>; then the author linked to its GitHub page. Only the title is cut, never the
    link. A title Severino would read as a command gets COMMAND_PREFIX. For kind dependabot-pr the link reads
    PR #<n>."""
    title = truncate(neutralise(title))
    if COMMAND_START.match(title):
        title = truncate(COMMAND_PREFIX + title)
    label = f"PR #{number}" if kind == KIND_PR else f"#{number}"
    return f"<@{bot}> {escape(title)} <{escape(url)}|{label}>\nOpened by {author_link(author)}"


def agent_text(mention, repository, url, card_key, kind=DEFAULT_KIND):
    """The tag for the triage agent; the card key goes in parentheses at the end, and is left out when unknown."""
    what = "deste PR do Dependabot" if kind == KIND_PR else "desta issue"
    text = f"{mention} faça a triagem {what} de `{escape(repository)}` e passe ao agente do domínio: {url}"
    return f"{text} ({card_key})" if card_key else text


def sections(body):
    """The body's `### <heading>` sections in order, as (lowercased heading, value) pairs; `_No response_` is ''.
    Code fences are not parsed: a heading pasted inside one is a section too, and form_field tells them apart by
    position instead."""
    text = (body or "").replace("\r\n", "\n")
    found = list(HEADING.finditer(text))
    result = []
    for i, heading in enumerate(found):
        end = found[i + 1].start() if i + 1 < len(found) else len(text)
        value = text[heading.end() : end].strip()
        result.append((heading.group(1).strip().lower(), "" if value == NO_RESPONSE else value))
    return result


def form_field(body, label, allowed=()):
    """Value of an issue-form section (`### <label>`), or '' when unanswered.

    Priority and Classification are read from the form's own run of `### Priority`, `### Classification` and
    `### Checklist`, so a heading pasted into a text field, before or after the dropdowns, does not count. The
    form's run is the first one followed by `### Additional Context` or by the end of the body, which is where
    every issue form puts it; without such a run, the first run in the body. Without any run (an edited body, or
    another label), the first `### <label>` section whose value is in `allowed` wins; failing that, the first
    answered one, so the caller can tell an invalid value from an unanswered field."""
    label = label.strip().lower()
    found = sections(body)
    if label in FORM_RUN:
        names = [name for name, _ in found]
        size = len(FORM_RUN)
        runs = [i for i in range(len(found) - size + 1) if tuple(names[i : i + size]) == FORM_RUN]
        at_tail = [i for i in runs if i + size == len(names) or names[i + size] == FORM_TAIL]
        if runs:
            return found[(at_tail or runs)[0] + FORM_RUN.index(label)][1]
    values = [value for name, value in found if name == label]
    for value in values:
        if value.lower() in allowed:
            return value
    return next((value for value in values if value), "")


def resolve(explicit, body, label, allowed, name):
    """Explicit input wins (and must be valid); else the body's value, if valid."""
    explicit = explicit.strip().lower()
    if explicit:
        if explicit not in allowed:
            raise CardError(f"{name} must be one of {', '.join(allowed)}, got '{explicit}'.")
        return explicit, "input"
    value = form_field(body, label, allowed).lower()
    if value in allowed:
        return value, "issue form"
    return "", ("issue form: invalid value" if value else "issue form: not answered")


# ----------------- Config -----------------


def read_issue_file(path):
    """The issue from the runner-local JSON file the routine writes: title, url, author and body. Nothing of its
    content goes into an error, which reaches the run log."""
    try:
        with open(path, encoding="utf-8") as fh:
            issue = json.load(fh)
    except (OSError, ValueError):
        raise CardError("issue-file could not be read as JSON.") from None
    if not isinstance(issue, dict):
        raise CardError("issue-file must hold a JSON object.")
    user = issue.get("user") if isinstance(issue.get("user"), dict) else {}

    def text(value):
        return value if isinstance(value, str) else ""

    return {
        "title": text(issue.get("title")),
        "url": text(issue.get("html_url") or issue.get("url")),
        "author": text(issue.get("author") or user.get("login")),
        "body": text(issue.get("body")),
    }


def read_config(env):
    def get(name):
        return (env.get(name) or "").strip()

    kind = get("KIND") or DEFAULT_KIND
    if kind not in KINDS:
        raise CardError(f"kind must be one of {', '.join(KINDS)}.")
    issue_file = get("ISSUE_FILE")
    if issue_file:
        issue = read_issue_file(issue_file)
    else:
        issue = {
            "title": get("ISSUE_TITLE"),
            "url": get("ISSUE_URL"),
            "author": get("ISSUE_AUTHOR"),
            "body": env.get("ISSUE_BODY") or "",
        }
    # A pull request's body is never read: it is not parsed for the form, so what it says cannot steer the card.
    body = "" if kind == KIND_PR else issue["body"]
    priority, priority_from = resolve(get("PRIORITY"), body, "Priority", PRIORITIES, "priority")
    if not priority:
        priority, priority_from = DEFAULT_PRIORITY, f"default, {priority_from}"
    classification, classification_from = resolve(
        get("CLASSIFICATION"), body, "Classification", CLASSIFICATIONS, "classification"
    )
    if kind == KIND_PR:
        priority_from = "input" if get("PRIORITY") else "default, not set"
        classification_from = "input" if classification else "not set"
    cfg = {
        "kind": kind,
        "token": get("SLACK_TOKEN"),
        "channel": get("CHANNEL"),
        "number": get("ISSUE_NUMBER").lstrip("#"),
        "title": issue["title"].strip(),
        "url": issue["url"].strip(),
        "author": issue["author"].strip(),
        "repository": get("REPOSITORY"),
        "priority": priority,
        "priority_from": priority_from,
        "classification": classification,
        "classification_from": classification_from,
        "bot": get("TASK_BOT_USER_ID") or (SEVERINO_USER_ID if kind == KIND_PR else ""),
        "agent": get("AGENT"),
        "wait": get("WAIT_SECONDS") or "60",
        "dry_run": get("DRY_RUN").lower() == "true",
    }
    # A dry run calls nothing, so it can show the task bot's mention without its id.
    if cfg["dry_run"] and not cfg["bot"]:
        cfg["bot"] = DRY_RUN_BOT
    missing = [
        name
        for name, key in (
            ("issue-number", "number"),
            ("issue-title", "title"),
            ("issue-url", "url"),
            ("issue-author", "author"),
            ("repository", "repository"),
            ("task-bot-user-id", "bot"),
        )
        if not cfg[key]
    ]
    if not cfg["dry_run"]:
        missing += [n for n, k in (("slack-token", "token"), ("channel", "channel")) if not cfg[k]]
    if missing:
        raise CardError(f"missing input(s): {', '.join(missing)}.")
    if not cfg["number"].isdigit():
        raise CardError(f"issue-number must be a number, got '{cfg['number']}'.")
    if not cfg["url"].startswith("https://"):
        raise CardError("issue-url must be an https:// URL.")
    if not cfg["bot"].isalnum():
        raise CardError("task-bot-user-id must be a Slack user id (letters and digits).")
    agent = cfg["agent"]
    if agent and not (USER_ID.match(agent) or (agent.startswith("@") and agent[1:].strip())):
        raise CardError(f"agent must be a Slack user id (U… or W…) or a @name, got '{agent}'.")
    if not cfg["wait"].isdigit() or int(cfg["wait"]) < 1:
        raise CardError(f"wait-seconds must be a positive number, got '{cfg['wait']}'.")
    cfg["wait"] = int(cfg["wait"])
    return cfg


# ----------------- Conversation -----------------


def ts_key(ts):
    whole, _, frac = (ts or "0").partition(".")
    return (int(whole or 0), int(frac or 0))


class Thread:
    """The Slack thread of one issue, and the wait for the bot's answers."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.channel = cfg["channel"]
        self.root_ts = ""
        self.last_ts = ""
        self.card = {"card-key": "", "card-url": ""}

    def outputs(self):
        return {"message-ts": self.root_ts, **self.card}

    def fail(self, message):
        if self.root_ts:
            message += (
                f" The issue message is in channel {self.channel}, message-ts {self.root_ts}; "
                "finish the card in its thread."
            )
        raise CardError(message, outputs=self.outputs())

    def post(self, text, what):
        params = {"channel": self.channel, "text": text, "unfurl_links": "false", "unfurl_media": "false"}
        if self.root_ts:
            params["thread_ts"] = self.root_ts
        answer = http_post("chat.postMessage", self.cfg["token"], params)
        if not answer.get("ok") or not answer.get("ts"):
            self.fail(f"Slack refused {what}: {answer.get('error', 'no ts in answer')}.")
        self.last_ts = answer["ts"]
        if not self.root_ts:
            self.root_ts = answer["ts"]
            self.channel = answer.get("channel") or self.channel

    def bot_replies(self):
        """The bot's messages in the thread newer than our last post."""
        answer = http_post(
            "conversations.replies",
            self.cfg["token"],
            {"channel": self.channel, "ts": self.root_ts, "oldest": self.last_ts, "limit": "100"},
        )
        if not answer.get("ok"):
            if answer.get("error") == "ratelimited":
                return []
            self.fail(f"Slack refused to read the thread: {answer.get('error', 'unknown')}.")
        return [
            m
            for m in answer.get("messages", [])
            if m.get("user") == self.cfg["bot"] and ts_key(m.get("ts")) > ts_key(self.last_ts)
        ]

    def wait_for(self, matches, step):
        """Poll the thread until a bot reply satisfies `matches`; return its text."""
        deadline = monotonic() + self.cfg["wait"]
        while True:
            for message in self.bot_replies():
                text = message.get("text", "")
                # Errors first: "Nenhuma tarefa pendente … definir prioridade"
                # would otherwise read as the priority question.
                # Its text stays in Slack: it can name people, and the job log may be public.
                if BOT_ERROR.search(text):
                    self.fail(f"Severino answered with an error while {step}; its reply is in the Slack thread.")
                if matches(text):
                    return text
            if monotonic() >= deadline:
                self.fail(f"Timed out after {self.cfg['wait']}s {step}.")
            sleep(POLL_SECONDS)


def list_all(cfg, method, params, key, rate_limited, missing_scope, refused):
    """Yield every item of a paginated list method (cursor, limit 1000), waiting out rate limits (Retry-After) up to
    RATE_LIMIT_BUDGET. The CardError texts: rate_limited(seconds waited) for a lasting rate limit, missing_scope,
    and refused(Slack's error) for any other refusal. Callables, so a user-chosen name never goes through format."""
    cursor, waited = "", 0
    while True:
        page = dict(params, limit="1000")
        if cursor:
            page["cursor"] = cursor
        answer = http_post(method, cfg["token"], page)
        if not answer.get("ok"):
            error = answer.get("error", "unknown")
            if error == "ratelimited":
                delay = max(POLL_SECONDS, answer.get("retry_after") or POLL_SECONDS)
                if waited + delay > RATE_LIMIT_BUDGET:
                    raise CardError(rate_limited(waited))
                waited += delay
                sleep(delay)
                continue
            if error == "missing_scope":
                raise CardError(missing_scope)
            raise CardError(refused(error))
        yield from answer.get(key, [])
        cursor = (answer.get("response_metadata") or {}).get("next_cursor") or ""
        if not cursor:
            return


def resolve_channel(cfg):
    """The channel id for cfg["channel"]: an id passes through; a #name is looked up among the channels the bot can
    see (conversations.list, public and private, the private ones only where it is a member). chat.postMessage takes
    a name only for a public channel, and conversations.replies needs the id, so a name is always resolved first."""
    channel = cfg["channel"]
    if not channel.startswith("#"):
        return channel
    name = channel[1:].strip().lower()
    channels = list_all(
        cfg,
        "conversations.list",
        {"types": "public_channel,private_channel", "exclude_archived": "true"},
        "channels",
        lambda waited: f"Slack kept rate-limiting the channel list while looking up {channel} ({waited}s waited); "
        "run it again later, or set the channel id instead of its name.",
        f"cannot look up {channel}: the bot token lacks channels:read and groups:read. Add both "
        "scopes and reinstall the app, or set the channel id instead of its name.",
        lambda error: f"Slack refused to list channels while looking up {channel}: {error}.",
    )
    for item in channels:
        if (item.get("name") or "").lower() == name:
            return item["id"]
    raise CardError(
        f"channel {channel} not found: it does not exist, is archived, or is private and the bot was not "
        "invited (invite it with /invite in the channel)."
    )


def resolve_agent(cfg):
    """The user id for cfg["agent"]: an id (U…/W…) passes through; a @name is looked up in users.list, bot users
    included (the agents are Slack apps) and deleted users skipped, case-insensitively on the handle (`name`), the
    display name and the real name. A handle match wins at once; otherwise the display or real name must point to
    a single user."""
    agent = cfg["agent"]
    if not agent.startswith("@"):
        return agent
    name = agent[1:].strip().lower()
    users = list_all(
        cfg,
        "users.list",
        {},
        "members",
        lambda waited: f"Slack kept rate-limiting the user list while looking up {agent} ({waited}s waited); "
        "run it again later, or set the agent's user id instead of its name.",
        f"cannot look up {agent}: the bot token lacks users:read. Add the scope and reinstall the app, "
        "or set the agent's user id instead of its name.",
        lambda error: f"Slack refused to list users while looking up {agent}: {error}.",
    )
    others = set()
    for user in users:
        if user.get("deleted") or not user.get("id"):
            continue
        if (user.get("name") or "").lower() == name:
            return user["id"]
        profile = user.get("profile") or {}
        names = (profile.get("display_name"), user.get("real_name"), profile.get("real_name"))
        if any((n or "").strip().lower() == name for n in names):
            others.add(user["id"])
    if len(others) == 1:
        return others.pop()
    if others:
        raise CardError(
            f"agent {agent} matches several Slack users ({', '.join(sorted(others))}); set its user id instead."
        )
    raise CardError(
        f"agent {agent} not found among the workspace's Slack users (handle, display name or real name); "
        "check the name, or set its user id instead."
    )


def messages(cfg):
    bot = cfg["bot"]
    sent = [
        root_text(bot, cfg["author"], cfg["title"], cfg["number"], cfg["url"], cfg["kind"]),
        f"<@{bot}> {cfg['priority']}",
    ]
    if cfg["classification"]:
        sent.append(f"<@{bot}> label {cfg['classification']}")
    return sent


def run(env, out=print):
    """Open the card. Returns the outputs; raises CardError on failure."""
    cfg = read_config(env)
    root, priority_reply, *label_reply = messages(cfg)

    if cfg["dry_run"]:
        out("Dry run: nothing is posted to Slack.")
        out(f"Priority: {cfg['priority']} ({cfg['priority_from']})")
        out(
            f"Classification: {cfg['classification'] or 'none, the label step is skipped'} "
            f"({cfg['classification_from']})"
        )
        out(f"Message 1 (channel {cfg['channel'] or '<unset>'}):")
        # The author's login stays out of the run log.
        placeholder = DRY_RUN_PR_AUTHOR if cfg["kind"] == KIND_PR else DRY_RUN_AUTHOR
        out(root.rsplit("\nOpened by ", 1)[0] + f"\nOpened by {placeholder}")
        out("Message 2 (in the thread, after Severino asks for the priority):")
        out(priority_reply)
        if label_reply:
            out("Message 3 (in the thread, after Severino creates the card):")
            out(label_reply[0])
        if cfg["agent"]:
            agent = cfg["agent"]
            mention = f"<@{agent}>" if not agent.startswith("@") else f"<{agent}, resolved to its user id>"
            last = "applies the label" if label_reply else "creates the card"
            out(f"Message {3 + len(label_reply)} (in the thread, after Severino {last}; no answer awaited):")
            # The card key exists only once Severino creates the card.
            out(agent_text(mention, cfg["repository"], cfg["url"], "MAP-?", cfg["kind"]))
        else:
            out("No agent: the thread ends with Severino's last answer.")
        return {"message-ts": "", "card-key": "", "card-url": ""}

    cfg["channel"] = resolve_channel(cfg)
    agent_id = resolve_agent(cfg) if cfg["agent"] else ""
    thread = Thread(cfg)
    thread.post(root, "the issue message")
    thread.wait_for(lambda t: bool(PRIORITY_PROMPT.search(t)), "waiting for Severino to ask the priority")

    thread.post(priority_reply, "the priority reply")
    created = thread.wait_for(
        lambda t: bool(CREATED.search(t) or CARD_LINK.search(t)), "waiting for Severino to create the card"
    )
    link = CARD_LINK.search(created)
    if link:
        thread.card = {"card-key": link.group(2), "card-url": link.group(1)}
    else:
        key = CARD_KEY.search(created)
        thread.card = {"card-key": key.group(0) if key else "", "card-url": ""}

    if label_reply:
        label = cfg["classification"]
        thread.post(label_reply[0], "the label reply")
        thread.wait_for(
            lambda t: "classificada como" in t.lower() and label in t,
            f"waiting for Severino to apply the label {label}",
        )

    if agent_id:
        thread.post(
            agent_text(f"<@{agent_id}>", cfg["repository"], cfg["url"], thread.card["card-key"], cfg["kind"]),
            "the agent tag",
        )
        out(f"Tagged the agent {cfg['agent']} ({agent_id}) in the thread.")
    else:
        out("No agent configured (input agent is empty); the thread ends without an agent tag.")

    noun = "Pull request" if cfg["kind"] == KIND_PR else "Issue"
    out(
        f"{noun} #{cfg['number']} is card {thread.card['card-key'] or '(key not found)'} "
        f"(priority {cfg['priority']}, classification {cfg['classification'] or 'needs-classification'}); "
        f"message-ts {thread.root_ts}."
    )
    return thread.outputs()


def write_outputs(path, **values):
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        for key, value in values.items():
            fh.write(f"{key}={value}\n")


def main():
    env = dict(os.environ)
    try:
        outputs = run(env)
    except CardError as exc:
        write_outputs(env.get("GITHUB_OUTPUT"), **exc.outputs)
        print(f"::error::{exc}")
        return 1
    write_outputs(env.get("GITHUB_OUTPUT"), **outputs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
