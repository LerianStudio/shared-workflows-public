#!/usr/bin/env python3
"""One sweep of the Dependabot repository card: one Slack thread per repository.

Usage: python3 -I sweep.py   (see action.yml for the environment)

The file has three layers.

  1. Texts and parsing (pure). Every pt-BR text Hob-bot posts, the priority rule, and `parse_thread`, which turns a
     Slack thread into a `Card`: its kind (new repository card or legacy per-PR card), terminal state, status,
     Severino's confirmations, and Hob-bot's own append-only record (member lines, commands, tags, alerts).
  2. Plan (pure). `plan(gh, threads, now, cfg)` decides, from GitHub facts and the parsed threads, which actions
     each card needs. No I/O, no clock: `now` is an argument. The actions carry their final text.
  3. Collect and execute (I/O): reading GitHub and Slack, posting, waiting, the dry-run printout and `main`.
     Marked "LAYER 3" below.

The repository comes from GITHUB_REPOSITORY, never from an input. The repository is public, so logs print only
actions, PR numbers and counts, never Slack text, titles, names or tokens.

Data shapes (the contract between layers 2 and 3)

  cfg (dict)
    repo             "Owner/name" (GITHUB_REPOSITORY)
    hob              Hob-bot's own user id (auth.test), the only author whose lines count as the record
    severino         Severino's user id, the only author whose replies and reactions count for status
    agent            the triage agent's user id (Noro), tagged for every batch
    reviewer         the reviewer's user id (Sarah) or "": the only author whose messages count as progress;
                     empty turns retries and the alert off, and the hand-off gate is time-based only
    alert            Slack user group id for alerts (no "S" prefix stripping: the bare id) or "": empty skips alerts.
                     Set by setup_slack, which resolves an @handle (alert_input) to the id
    classification   label sent to Severino ("security")
    batch_max, quiet_minutes, busy_hours   ints (defaults 5, 20, 2)
    only_prs         frozenset of PR numbers (the `only-prs` test-run filter) or empty: when set, only these unplaced
                     PRs may open or join a card in this run (readiness is computed over all of them first)

  gh (dict)
    open     list of {"number": int, "priority": "low|medium|high|urgent", "created_at": epoch seconds}: the open
             Dependabot PRs of this repository (author, head and base already checked by the collector)
    known    {number: {"state": "open|closed|merged", "closed_at": epoch|None, "superseded_by": int|None,
             "by_dependabot": bool}} for the PRs `members_to_lookup` asked about (members of a live card that the
             record says are open or closed but that are not in `open`)

  threads (list)    [{"root": message, "replies": [message, ...] | None}], one per Slack root that may be a card.
    message = {"ts": "1766400000.000100", "user": "U...", "text": "...", "reactions": [{"name", "users"}]}
    (reactions only matter on the root). `replies` excludes the root; read it with a cursor.
    A thread that passed the page cap is {"root": message, "replies": [], "unreadable": True}: a live card that
    cannot be read (its PRs count as placed, nothing is planned for it, it counts in cards-failed).

  plan() returns [{"card": root_ts | None, "kind": "legacy|new|open", "actions": [action, ...]}], legacy cards
  first, then older new cards, then the target (the newest live new card), then the entry that opens a card.
  Only entries with at least one action are returned. Each action is a dict with "type" and the fields below;
  a "text" is final (post it as is, in the card's thread, as Hob-bot).

    open_card       {text, prs, priority}  first message (top level); then Severino asks, answer, label, re-plan
    priority_answer {text, priority}       "<@SEV> low|medium|high|urgent"
    convert         {text, priority}       "<@SEV> convert to task <p>" (recovery only)
    label           {text}                 "<@SEV> label <classification>"
    update          {lines, text, end_line, prs}  one text that the executor posts as one or more messages cut at
                    line boundaries (`split_lines`); see `compose_update`
    tag             {kind, prs, text}      kind first | later | retry
    alert           {key, prs, text}       mention of the user group, once per key
    end             {command, text, members, check_unplaced, placed_elsewhere, attempt}  see `end_still_valid`
"""
import calendar
import http.client
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from time import sleep

API = "https://slack.com/api/"
TIMEOUT = 30

# ----------------- Defaults and constants -----------------

BATCH_MAX = 5
QUIET_MINUTES = 20
BUSY_HOURS = 2
CAP_HOURS = 3  # the oldest unplaced PR makes every unplaced PR ready after this long
BUSY_HARD_HOURS = 8  # IN PROGRESS counts as busy only when its last move is younger than this
RESEND_SECONDS = 600  # a step (answer, convert, label, end command) is not repeated sooner than this
MAX_ATTEMPTS = 3
# Slack advises at most 4,000 characters in `text` and may split a longer one into several messages; a split first
# message is no longer a card. Every text Hob-bot posts stays at or under this.
MAX_TEXT = 3800
PRIORITIES = ("low", "medium", "high", "urgent")
PRIORITY_RANK = {p: i for i, p in enumerate(PRIORITIES)}

TERMINAL_REACTIONS = ("done-2", "x", "deleted")
STATUS_REACTIONS = {
    "hourglass-2": "IN PROGRESS",
    "review": "TO REVIEW",
    "blocked": "BLOCKED",
    "double_vertical_bar": "ON HOLD",
}
PAUSED = ("BLOCKED", "ON HOLD")

FIRST_LINE2 = (
    "Card do repositório: os PRs que o Dependabot abrir depois entram nesta thread, e o Hob-bot avisa aqui "
    "quando um deles é mergeado ou fechado sem merge."
)
TRACKED_SUFFIX = "o card anterior foi encerrado com este PR aberto; ele não volta para a análise automática."
END_DELETE = "Nenhum PR deste card segue aberto e nenhum foi mergeado: o card vai ser deletado."
END_DONE = "Nenhum PR deste card segue aberto e pelo menos um foi mergeado: o card vai ser concluído."
PRIORITY_WORD = {
    "low": "prioridade baixa",
    "medium": "prioridade média",
    "high": "prioridade alta (atualização de segurança)",
    "urgent": "prioridade urgente",
}
ALERT_WHAT = {
    "delete": "o delete",
    "done": "o done",
}
# The two ways out of a card that has no Map task (the "create" alert): a person creates the task in the thread, or
# deletes the first message, which makes the card's PRs unplaced again, so the next sweep opens another card.
CREATE_WAYS_OUT = (
    "Uma pessoa precisa criar a tarefa nesta thread ou apagar a primeira mensagem, para que a próxima varredura "
    "abra outro card."
)

# Severino's replies (severino-bot d6f2cc7: utils/messages.py, handlers/slack_events.py). Each matcher takes the
# whole fixed shape of the reply, anchored at the start: Severino also echoes other people's text (for example
# "Label inválida: `...`") and posts AI recaps, so a phrase found anywhere in a reply proves nothing.
_KEY = r"[A-Z][A-Z0-9]*-\d+"
_LINK = r"<([^|>\s]+)\|(" + _KEY + r")>"
_LINK_ANY = r"<[^|>\s]+\|" + _KEY + r">"
SEV_ASK = re.compile(r"<@[UW][A-Z0-9]+> qual a prioridade desta tarefa\?")  # re.match
SEV_NO_PENDING = re.compile(r"Nenhuma tarefa pendente encontrada para definir prioridade\. :error-win:")  # fullmatch
# Slack may return a Unicode emoji of a published message in its colon form, so the four matchers that carry an
# emoji (task created, assigned, help, done summary) take both.
SEV_TASK_CREATED = re.compile(r"Tarefa criada (?:✅|:white_check_mark:)\n• " + _LINK)  # re.match
SEV_HAS_TASK = re.compile(r"Esta thread já tem uma tarefa: (?:" + _LINK + r"|`?(" + _KEY + r"|\d+)`?)")  # fullmatch; Map's fallback names the bare task id
SEV_LABELLED = re.compile(_LINK_ANY + r" classificada como `([^`\n]+)`\.")  # fullmatch
SEV_MOVED = re.compile(r"O card " + _LINK_ANY + r" foi movido para \*([^*\n]+)\* :[A-Za-z0-9_+-]+:")  # fullmatch
SEV_DELETED = re.compile(r"O card (?:" + _LINK_ANY + r"|`[^`\n]+`) foi deletado :deleted:")  # fullmatch
SEV_ASSIGNED = re.compile(_LINK_ANY + r" atribuída para: <@[UW][A-Z0-9]+> (?:👤|:bust_in_silhouette:)")  # fullmatch
# Severino's help text (utils/messages.py create_help_message): the reply to a priority word in a thread that already
# has a task.
SEV_NAME = "severino"  # Severino's BOT_NAME (utils/messages.py is_bot_mentioned: a plain-text "@name", any case)


def mentions_severino(text, sev):
    """Severino's own rule (is_bot_mentioned): a plain-text `@severino` in any case, or its `<@id>` mention."""
    text = text or ""
    return f"@{SEV_NAME}" in text.lower() or f"<@{sev}>" in text


SEV_HELP = re.compile(r"(?:🤖|:robot_face:) \*Comandos do [^*\n]+:\*\n")  # re.match
# Severino's reply to a convert while it still holds the pending task (slack_events.py thread_task): the priority
# answer is what it wants.
SEV_PENDING = re.compile(r"Esta thread já tem uma tarefa aguardando prioridade\. ")  # re.match
SEV_DONE = re.compile(r"(?:📝|:memo:) \*Resumo da atividade\* " + _LINK_ANY + r":")  # re.match
TERMINAL_STATUS = ("DONE", "CANCELED", "CANCELLED")

TAG_FIRST = "faça a triagem destes PRs do Dependabot"
TAG_LEGACY = "faça a triagem deste PR do Dependabot"
TAG_LATER = "novos PRs do Dependabot"
TAG_RETRY = "nova tentativa"

# Texts that carry a Severino-unsafe shape: a card key, a literal mention of the bot.
KEY_SHAPES = (
    re.compile(r"<[^>|]*\|[A-Z][A-Z0-9]*-\d+>"),
    re.compile(r"\[[A-Z][A-Z0-9]*-\d+\]"),
    re.compile(r"/browse/"),
    re.compile(r"/tarefas/"),
)


class SweepError(Exception):
    """A failure that stops the run; the message is safe for a public log."""


class ListTooLong(SweepError):
    """A paginated GitHub or Slack list filled the page cap."""


# =============================================================================================================
# LAYER 1: texts and parsing
# =============================================================================================================


def pr_url(repo, number):
    return f"https://github.com/{repo}/pull/{number}"


def pr_link(repo, number):
    return f"<{pr_url(repo, number)}|PR #{number}>"


def first_message(cfg, numbers):
    """The card's first message: it mentions Severino and lists the PRs given (numbers and links only); `plan` passes
    the ready PRs that fit (`fit_prs`)."""
    links = ", ".join(pr_link(cfg["repo"], n) for n in sorted(numbers))
    return f"<@{cfg['severino']}> PRs do Dependabot em `{cfg['repo']}`: {links}\n{FIRST_LINE2}"


def fit_prs(render, numbers, limit=MAX_TEXT):
    """The leading PRs of `numbers` (at least one) whose `render(prs)` text stays within `limit` characters."""
    out = []
    for n in numbers:
        if out and len(render(out + [n])) > limit:
            break
        out.append(n)
    return out


def split_lines(text, limit=MAX_TEXT):
    """A multi-line text cut at line boundaries into parts of at most `limit` characters (a line is never cut)."""
    parts, current = [], ""
    for line in text.split("\n"):
        if current and len(current) + 1 + len(line) > limit:
            parts.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        parts.append(current)
    return parts


def cmd_priority(cfg, priority):
    return f"<@{cfg['severino']}> {priority}"


def cmd_convert(cfg, priority):
    return f"<@{cfg['severino']}> convert to task {priority}"


def cmd_label(cfg):
    return f"<@{cfg['severino']}> label {cfg['classification']}"


def cmd_end(cfg, command):
    return f"<@{cfg['severino']}> {command}"


def tag_text(cfg, kind, numbers, key):
    urls = ", ".join(pr_url(cfg["repo"], n) for n in numbers)
    agent, repo = cfg["agent"], cfg["repo"]
    if kind == "first":
        return f"<@{agent}> faça a triagem destes PRs do Dependabot de `{repo}` e passe ao agente do domínio: {urls} ({key})"
    if kind == "later":
        return (
            f"<@{agent}> novos PRs do Dependabot de `{repo}` neste card: {urls} ({key}). "
            "O card já tem dono: passe só estes PRs a ele."
        )
    return (
        f"<@{agent}> nova tentativa: estes PRs do Dependabot de `{repo}` ainda não têm análise: {urls} ({key}). "
        "Passe-os de novo ao dono do card."
    )


def line_closed(cfg, number, superseded_by=None, by_dependabot=False):
    link = pr_link(cfg["repo"], number)
    if superseded_by:
        return f"{link} fechado sem merge: o Dependabot o substituiu pelo {pr_link(cfg['repo'], superseded_by)}."
    if by_dependabot:
        return f"{link} fechado sem merge pelo Dependabot."
    return f"{link} fechado sem merge."


def line_merged(cfg, number):
    return f"{pr_link(cfg['repo'], number)} mergeado."


def line_reopened(cfg, number):
    return f"{pr_link(cfg['repo'], number)} reaberto."


def line_joined(cfg, number, priority, tracked_only=False):
    link = pr_link(cfg["repo"], number)
    if tracked_only:
        return f"{link} entrou neste card · {TRACKED_SUFFIX}"
    return f"{link} entrou neste card · {PRIORITY_WORD.get(priority, PRIORITY_WORD['medium'])}"


def alert_watchdog_text(cfg, numbers):
    links = ", ".join(pr_link(cfg["repo"], n) for n in sorted(numbers))
    return (
        f"<!subteam^{cfg['alert']}> estes PRs do Dependabot seguem sem análise automática depois de uma nova "
        f"tentativa: {links}. Uma pessoa do time precisa revisá-los."
    )


def alert_command_text(cfg, key, silent=False):
    """The alert of a step Severino did not confirm. For "create", `silent` says Severino never answered the first
    message (no attempt was made, so no "three attempts" and no Map task to end); otherwise the attempts ran out."""
    group = f"<!subteam^{cfg['alert']}>"
    if key == "create":
        if silent:
            return (
                f"{group} o Severino não respondeu à primeira mensagem deste card (não pediu a prioridade), então não há "
                "tarefa no Map. "
                f"{CREATE_WAYS_OUT}"
            )
        return (
            f"{group} o Severino não confirmou a criação da tarefa deste card depois de três tentativas. "
            f"{CREATE_WAYS_OUT}"
        )
    what = f"a label {cfg['classification']}" if key == "label" else ALERT_WHAT[key]
    return f"{group} o Severino não confirmou {what} deste card em três tentativas. Uma pessoa precisa encerrá-lo."


def is_severino_safe(text, allow_mentions=()):
    """True when a Hob-bot text cannot trip Severino's other handlers: no literal @severino, no card
    key shape, and no mention other than the listed ones (user ids allowed to be mentioned)."""
    if re.search(r"@severino", text, re.I):
        return False
    if any(shape.search(text) for shape in KEY_SHAPES):
        return False
    for mention in re.findall(r"<[@!][^>]*>", text):
        if mention not in allow_mentions:
            return False
    return True


# ----------------- Priority rule -----------------

STRICT_UPDATE_TYPE = re.compile(r"\s+update-type: version-update:semver-(major|minor|patch)")
RECORD_START = re.compile(r"-\s+dependency-name:")
ANY_UPDATE_TYPE = re.compile(r"\s+update-type:")


def priority_for(base_ref, version_updates_branch, commit_message):
    """(priority, source) of a Dependabot PR, from fixed facts only. A base other than the version-updates branch
    is a security update (high). Otherwise only the last strict `updated-dependencies:` block of the head commit
    message counts: low when every record is a strict non-major update type, else medium. Nothing from the message
    is ever printed; the caller prints only the priority and source."""
    if version_updates_branch and base_ref != version_updates_branch:
        return "high", "security update"
    in_block = closed = bad = major = False
    seen = records = 0
    for line in (commit_message or "").split("\n"):
        line = line.rstrip("\r")
        if line == "updated-dependencies:":
            in_block, closed, bad, major, seen, records = True, False, False, False, 0, 0
            continue
        if not in_block:
            continue
        if line == "...":
            in_block, closed = False, True
            continue
        if RECORD_START.match(line):
            records += 1
        if ANY_UPDATE_TYPE.match(line):
            strict = STRICT_UPDATE_TYPE.fullmatch(line)
            if strict:
                seen += 1
                if strict.group(1) == "major":
                    major = True
            else:
                bad = True
    if closed and not bad and not major and seen > 0 and seen == records:
        return "low", "update type"
    return "medium", "update type"


def max_priority(priorities):
    best = "medium"
    best_rank = -1
    for p in priorities:
        if PRIORITY_RANK.get(p, -1) > best_rank:
            best, best_rank = p, PRIORITY_RANK[p]
    return best


# ----------------- Thread parser -----------------


class Member:
    """A PR of a card. `state` is the last record line's (open, closed, merged); `tracked_only` marks a PR that
    came from a card a person ended."""

    def __init__(self, number, state, ts):
        self.number = number
        self.state = state
        self.ts = ts  # ts of the last line that set the state (the root's for a listed PR)
        self.tracked_only = False
        self.superseded_by = None


class Tag:
    def __init__(self, ts, kind, prs):
        self.ts = ts
        self.kind = kind
        self.prs = prs


class Card:
    def __init__(self, ts, kind, root_prs):
        self.ts = ts
        self.kind = kind  # "new" | "legacy"
        self.root_prs = root_prs
        self.terminal = False
        self.status = ""
        self.moves = []  # [(ts, STATUS)] Severino's "foi movido para"
        self.asks = []  # ts of Severino's priority prompts
        self.no_pending = []  # ts of "Nenhuma tarefa pendente"
        self.helps = []  # ts of Severino's help text
        self.waiting_replies = []  # ts of "Esta thread já tem uma tarefa aguardando prioridade"
        self.mentions = []  # ts of messages by anyone but Hob-bot and Severino that mention Severino
        self.sev_msgs = []  # ts of every Severino message
        self.newest = 0.0  # ts of the newest message of the thread read (the root when it has no replies)
        self.ends = []  # ts of every move to DONE/CANCELED and every done summary
        self.deleted = False
        self.key = ""
        self.confirmed = False
        self.assigned = False  # Severino said "atribuída para: <@user>": the card has an owner
        self.labelled = False
        self.members = {}
        self.last_event_ts = 0.0  # last member line or listing
        self.end_lines = []  # [(ts, "done"|"delete")]
        self.end_commands = []  # [ts] of "<@SEV> done|delete"
        self.end_floor = 0.0  # ts of the latest end confirmation or reopen: the end attempts count from there
        self.priority_answers = []  # [(ts, priority)]
        self.converts = []  # [(ts, priority)]
        self.labels = []  # [ts]
        self.tags = []
        self.alerts = []  # [(ts, key, prs)]
        self.results = []  # [(ts, {numbers})] reviewer messages that start with "Resultado:"

    # -- derived --
    def tags_of(self, number):
        return [t for t in self.tags if number in t.prs]

    def last_tag_ts(self, number):
        tags = self.tags_of(number)
        return tags[-1].ts if tags else None

    def has_progress(self, number):
        """Progress of PR N: a reviewer message after N's last tag, starting "Resultado:", with N's URL."""
        last = self.last_tag_ts(number)
        if last is None:
            return False
        return any(ts > last and number in prs for ts, prs in self.results)

    def alerted(self):
        out = set()
        for _, key, prs in self.alerts:
            if key == "watchdog":
                out |= set(prs)
        return out

    def alert_keys(self, since=0.0):
        """Keys of the alerts posted after `since` (a ts)."""
        return {key for ts, key, _ in self.alerts if ts > since}

    def last_move(self, status):
        times = [ts for ts, s in self.moves if s == status]
        return max(times) if times else None


def _ts(message):
    try:
        return float(message.get("ts") or 0)
    except (TypeError, ValueError):
        return 0.0


def _repo_re(repo):
    """GitHub names are case-insensitive: a case-only rename keeps the old casing in Slack."""
    return "(?i:" + re.escape(repo) + ")"


def _pull_link_re(repo):
    return re.compile(r"<https://github\.com/" + _repo_re(repo) + r"/pull/(\d{1,9})\|PR #\1>")


def _pull_url_numbers(repo, text, boundary=r"(?=[|> \t\r\n]|$)"):
    """PR numbers of `github.com/<repo>/pull/N` URLs in a text, each followed by `boundary` (for progress: |, >, a
    space or the end; a tag's raw URLs are followed by a comma, a parenthesis or a full stop as well)."""
    pattern = r"github\.com/" + _repo_re(repo) + r"/pull/(\d{1,9})" + boundary
    return [int(n) for n in re.findall(pattern, text)]


def classify_root(cfg, root):
    """("new"|"legacy"|None, [PR numbers listed]) for a top-level message. Only Hob-bot's own messages count."""
    if not root or root.get("user") != cfg["hob"]:
        return None, []
    text = root.get("text") or ""
    sev, repo = cfg["severino"], cfg["repo"]
    loose = r"<https://github\.com/" + _repo_re(repo) + r"/pull/\d{1,9}\|PR #\d{1,9}>"
    new_head = re.compile(
        r"<@" + re.escape(sev) + r"> PRs do Dependabot em `" + _repo_re(repo) + r"`: " + f"{loose}(?:, {loose})*"
    )
    lines = text.split("\n")
    if len(lines) == 2 and new_head.fullmatch(lines[0]) and lines[1] == FIRST_LINE2:
        strict = [int(m.group(1)) for m in _pull_link_re(repo).finditer(lines[0])]
        if len(strict) == lines[0].count("|PR #"):  # every link's label matches its URL
            return "new", sorted(set(strict))
    if text.startswith(f"<@{sev}> ") and "\nOpened by " in text:
        found = _pull_link_re(repo).findall(text)
        if len(found) == 1:
            return "legacy", [int(found[0])]
    return None, []


def parse_thread(cfg, thread):
    """A `Card`, or None when the root is not a card of this repository. Only Hob-bot's id counts for the record,
    only Severino's for status and confirmations, only the reviewer's for progress; text by anyone else changes
    nothing, with one exception: a message by another user that mentions Severino is recorded (`card.mentions`)
    only to rule out a Severino help reply as proof of a task, since Severino also helps a person who mentions it."""
    root = thread.get("root") or {}
    kind, root_prs = classify_root(cfg, root)
    if not kind:
        return None
    hob, sev, reviewer = cfg["hob"], cfg["severino"], cfg.get("reviewer", "")
    repo = cfg["repo"]
    root_ts = _ts(root)
    card = Card(root_ts, kind, root_prs)
    for n in root_prs:
        card.members[n] = Member(n, "open", root_ts)
    card.last_event_ts = root_ts
    card.newest = max([root_ts] + [_ts(m) for m in thread.get("replies") or []])

    reaction_status = ""
    reaction_end = False
    for reaction in root.get("reactions") or []:
        if sev not in (reaction.get("users") or []):
            continue
        name = reaction.get("name")
        if name in TERMINAL_REACTIONS:
            reaction_end = True
            card.deleted = card.deleted or name == "deleted"
        elif name in STATUS_REACTIONS:
            reaction_status = STATUS_REACTIONS[name]

    link_re = _pull_link_re(repo)
    for msg in sorted(thread.get("replies") or [], key=_ts):
        ts, user, text = _ts(msg), msg.get("user"), msg.get("text") or ""
        if user == sev:
            card.sev_msgs.append(ts)
            _read_severino(card, ts, text, cfg)
        elif user == hob:
            _read_hob(card, ts, text, cfg, link_re)
        elif reviewer and user == reviewer and text.startswith("Resultado:"):
            card.results.append((ts, set(_pull_url_numbers(repo, text))))
        if user not in (sev, hob) and mentions_severino(text, sev):
            card.mentions.append(ts)

    # A card is over when Severino said so (text or reaction) and no later move reopened it; a deletion is final.
    ended = max(card.ends) if card.ends else None
    reopened = ended is not None and any(t > ended and s not in TERMINAL_STATUS for t, s in card.moves)
    card.terminal = card.deleted or ((ended is not None or reaction_end) and not reopened)
    # The end commands that count are those after the latest end confirmation or reopen: a card restarted after a
    # confirmed done is ended again with a fresh set of attempts.
    card.end_floor = max([ended] + [t for t, s in card.moves if t > ended and s not in TERMINAL_STATUS]) if ended else 0.0

    if reaction_status:
        card.status = reaction_status
    elif card.moves:
        card.status = card.moves[-1][1]
    return card


def sev_asks(text):
    return bool(SEV_ASK.match(text))


def sev_no_pending(text):
    return bool(SEV_NO_PENDING.fullmatch(text))


def sev_confirmation(text):
    """(key, url) when the reply is Severino's "task created" or "this thread already has a task", else None."""
    made = SEV_TASK_CREATED.match(text)
    if made:
        return made.group(2), made.group(1)
    has = SEV_HAS_TASK.fullmatch(text)
    if has:
        key = has.group(2) or has.group(3)
        return (f"MAP-{key}" if key.isdigit() else key), (has.group(1) or "")
    return None


def sev_labelled_as(text, label):
    match = SEV_LABELLED.fullmatch(text)
    return bool(match) and match.group(1) == label


def _read_severino(card, ts, text, cfg):
    moved = SEV_MOVED.fullmatch(text)
    if moved:
        status = " ".join(moved.group(1).upper().split())
        card.moves.append((ts, status))
        if status in TERMINAL_STATUS:
            card.ends.append(ts)
    if SEV_DONE.match(text):
        card.ends.append(ts)
    if SEV_DELETED.fullmatch(text):
        card.deleted = True
    if sev_asks(text):
        card.asks.append(ts)
    if sev_no_pending(text):
        card.no_pending.append(ts)
    if SEV_HELP.match(text):
        card.helps.append(ts)
    if SEV_PENDING.match(text):
        card.waiting_replies.append(ts)
    confirmation = sev_confirmation(text)
    if confirmation:
        card.confirmed, card.key = True, confirmation[0]
    if sev_labelled_as(text, cfg["classification"]):
        card.labelled = True
    if SEV_ASSIGNED.fullmatch(text):
        card.assigned = True


def _read_hob(card, ts, text, cfg, link_re):
    sev, agent, repo = cfg["severino"], cfg.get("agent", ""), cfg["repo"]
    if text.startswith("<!subteam^"):
        card.alerts.append((ts, _alert_key(text), _alert_prs(repo, text)))
        return
    if text.startswith(f"<@{sev}> "):
        rest = text[len(f"<@{sev}> "):]
        m = re.fullmatch(r"convert to task (low|medium|high|urgent)", rest)
        if m:
            card.converts.append((ts, m.group(1)))
        elif re.fullmatch(r"low|medium|high|urgent", rest):
            card.priority_answers.append((ts, rest))
        elif re.fullmatch(r"label \S+", rest):
            card.labels.append(ts)
        elif rest in ("done", "delete"):
            card.end_commands.append(ts)
        return
    if agent and text.startswith(f"<@{agent}> "):
        body = text[len(f"<@{agent}> "):]
        if body.startswith(TAG_FIRST):
            kind = "first"
        elif body.startswith(TAG_LATER):
            kind = "later"
        elif body.startswith(TAG_RETRY):
            kind = "retry"
        elif body.startswith(TAG_LEGACY):
            kind = "legacy"
        else:
            return
        prs = []
        for n in _pull_url_numbers(repo, body, r"(?!\d)"):
            if n not in prs:
                prs.append(n)
        card.tags.append(Tag(ts, kind, prs))
        return
    if text.startswith("<@"):
        return  # a mention of someone else: not a record line
    for line in text.split("\n"):
        _read_line(card, ts, line, link_re)


def _read_line(card, ts, line, link_re):
    if line == END_DELETE:
        card.end_lines.append((ts, "delete"))
        return
    if line == END_DONE:
        card.end_lines.append((ts, "done"))
        return
    m = link_re.match(line)
    if not m or not line[m.end():].startswith(" "):
        return
    number, rest = int(m.group(1)), line[m.end() + 1:]
    member = card.members.get(number)

    def set_state(state):
        nonlocal member
        if member is None:
            member = card.members[number] = Member(number, state, ts)
        member.state, member.ts = state, ts
        card.last_event_ts = max(card.last_event_ts, ts)

    if rest.startswith("entrou neste card"):
        set_state("open")
        if "não volta para a análise automática" in rest:
            member.tracked_only = True
    elif rest.startswith("fechado sem merge"):
        set_state("closed")
        sup = re.search(r"substituiu pelo " + link_re.pattern, rest)
        member.superseded_by = int(sup.group(1)) if sup else None
    elif rest == "mergeado.":
        set_state("merged")
    elif rest == "reaberto.":
        set_state("open")


def _alert_key(text):
    if "não respondeu à primeira mensagem" in text or "não confirmou a criação da tarefa" in text:
        return "create"
    m = re.search(r"não confirmou (o delete|o done|a label)", text)
    if m:
        return {"o delete": "delete", "o done": "done", "a label": "label"}[m.group(1)]
    return "watchdog"


def _alert_prs(repo, text):
    return [int(m.group(1)) for m in _pull_link_re(repo).finditer(text)]


# =============================================================================================================
# LAYER 2: plan (pure)
# =============================================================================================================


def _rank(priority):
    return PRIORITY_RANK.get(priority, 1)


def _sort_key(gh_open):
    def key(n):
        p = gh_open.get(n) or {}
        return (-_rank(p.get("priority")), p.get("created_at") or 0, n)

    return key


def _cfg_int(cfg, name, default):
    value = cfg.get(name)
    return default if value is None else int(value)


def _ended_by_sweep(card):
    """True when the sweep ended the card: its last end line is current (no member line after it) and an end
    command follows it. An older end line that was refused and then superseded by a new join does not count."""
    if not card.end_lines:
        return False
    last = max(ts for ts, _ in card.end_lines)
    return last >= card.last_event_ts and any(c > last for c in card.end_commands)


class _Ctx:
    """Facts shared by the planning of one sweep."""

    def __init__(self, gh, cards, now, cfg, blocked=()):
        self.cfg = cfg
        self.blocked = list(blocked)  # (kind, PR numbers) of live roots whose thread could not be read
        self.now = now
        self.open = {p["number"]: p for p in gh.get("open", [])}
        self.known = gh.get("known") or {}
        self.batch_max = _cfg_int(cfg, "batch_max", BATCH_MAX)
        self.quiet = _cfg_int(cfg, "quiet_minutes", QUIET_MINUTES) * 60
        self.busy = _cfg_int(cfg, "busy_hours", BUSY_HOURS) * 3600
        self.cards = cards
        self.live = [c for c in cards if not c.terminal]
        self.sort_key = _sort_key(self.open)
        placed = set()
        for card in self.live:
            for n in card.members:
                if self.state(card, n) == "open":
                    placed.add(n)
        for _, numbers in self.blocked:
            placed.update(numbers)
        self.placed = placed
        self.unplaced = sorted(n for n in self.open if n not in placed)
        self.readopt = self._readopted()
        news = [c for c in self.live if c.kind == "new"]
        self.target = max(news, key=lambda c: c.ts) if news else None

    def state(self, card, number):
        """open | closed | merged | None (unknown): GitHub first, the record as the fallback for a closed PR."""
        member = card.members[number]
        if number in self.open:
            return "open"
        known = self.known.get(number)
        if known and known.get("state") == "open":
            return "open"
        if known and known.get("state") in ("closed", "merged"):
            return known["state"]
        if member.state in ("closed", "merged"):
            return member.state
        return None

    def closed_at(self, card, number):
        known = self.known.get(number) or {}
        return known.get("closed_at") or card.members[number].ts or self.now

    def superseded_by(self, card, number):
        known = self.known.get(number) or {}
        return known.get("superseded_by") or card.members[number].superseded_by

    def _readopted(self):
        """Open PRs that sit on a card a person ended: no Hob-bot end line, member still open in the record."""
        out = set()
        for card in self.cards:
            if not card.terminal or _ended_by_sweep(card):
                continue
            for n, member in card.members.items():
                if member.state == "open" and n in self.open:
                    out.add(n)
        return out

    def tracked(self, card, number):
        member = card.members[number]
        return member.tracked_only or (number in self.readopt and not card.tags_of(number))

    # -- readiness --
    def ready(self):
        """The unplaced PRs that may join or open a card."""
        pool = [self.open[n] for n in self.unplaced]
        # Re-adopted (tracked-only) PRs may sit unplaced for days: they neither start nor shorten the quiet window and
        # never trigger the cap (both are computed over the normal PRs), and they never open a card alone (`plan`
        # needs a normal ready PR for that). Of any priority they join a live, confirmed target at the next sweep.
        normal = [p for p in pool if p["number"] not in self.readopt]
        if normal:
            newest = max(p["created_at"] for p in normal)
            oldest = min(p["created_at"] for p in normal)
            # No window means no wait, even for a PR opened after `now` was read (its age is negative).
            all_ready = not self.quiet or (self.now - newest >= self.quiet) or (self.now - oldest >= CAP_HOURS * 3600)
        else:
            all_ready = False
        ready = sorted(
            p["number"]
            for p in pool
            if p["number"] in self.readopt or all_ready or _rank(p.get("priority")) >= PRIORITY_RANK["high"]
        )
        only = self.cfg.get("only_prs")
        # The test-run filter narrows who may open or join a card; it never makes a PR ready sooner.
        return [n for n in ready if n in only] if only else ready


def members_to_lookup(cfg, threads, open_numbers):
    """PRs the collector must look up (GET pulls/N, plus comments and events for a close without merge): members
    of a live card whose record says open or closed but that are not in the open list."""
    cards = [c for c in (parse_thread(cfg, t) for t in threads) if c]
    open_set = set(open_numbers)
    out = set()
    for card in cards:
        if card.terminal:
            continue
        for n, m in card.members.items():
            if m.state in ("open", "closed") and n not in open_set:  # a closed one may have been reopened and merged
                out.add(n)
    return sorted(out)


def recorded_closed_members(cfg, threads, open_numbers):
    """The members of live cards that the record marks closed and that are not open: their close line is already
    posted, so a lookup reads only pulls/N for them (a reopen and merge)."""
    cards = [c for c in (parse_thread(cfg, t) for t in threads) if c]
    open_set = set(open_numbers)
    return frozenset(
        n for card in cards if not card.terminal for n, m in card.members.items() if m.state == "closed" and n not in open_set
    )


def card_priority(card, ctx):
    found = [ctx.open[n]["priority"] for n in card.root_prs if n in ctx.open]
    if not found:
        found = [ctx.open[n]["priority"] for n in card.members if n in ctx.open]
    return max_priority(found)


def _context(gh, threads, now, cfg):
    """The shared facts of one sweep, built from the open PRs and the card threads."""
    readable = [t for t in threads if not t.get("unreadable")]
    blocked = [classify_root(cfg, t["root"]) for t in threads if t.get("unreadable")]
    cards = [c for c in (parse_thread(cfg, t) for t in readable) if c]
    return _Ctx(gh, cards, now, cfg, blocked)


def plan(gh, threads, now, cfg):
    """The ordered actions for this sweep (see the module docstring for the shapes). Pure."""
    ctx = _context(gh, threads, now, cfg)
    result = []
    ready = ctx.ready()
    for card in sorted(ctx.live, key=lambda c: (c.kind != "legacy", c is ctx.target, c.ts)):
        is_target = card is ctx.target
        actions = _plan_card(ctx, card, is_target, ready if is_target else [])
        if actions:
            entry = {"card": _fmt_ts(card.ts), "kind": card.kind, "actions": actions}
            if card.kind == "new" and not (card.confirmed and card.labelled):
                # What the wait for Severino's answer needs from this read (it must not page the thread itself).
                entry["seen"] = {"sev": list(card.sev_msgs), "mentions": list(card.mentions), "newest": card.newest}
            result.append(entry)
    # A card that only re-adopted (tracked-only) PRs would never be tagged, so Severino would refuse its done: those
    # PRs wait for a card that a normal PR opens.
    no_new = not any(c.kind == "new" for c in ctx.live) and not any(k == "new" for k, _ in ctx.blocked)
    if ctx.target is None and any(n not in ctx.readopt for n in ready) and no_new:
        priority = max_priority(ctx.open[n]["priority"] for n in ready)
        # The highest priority first, so the root holds the card's priority. The PRs cut from the message are placed by
        # the next plan like any new PR: they join through the normal join path, after the quiet window if they are
        # newer than it.
        listed = fit_prs(lambda prs: first_message(cfg, prs), sorted(ready, key=ctx.sort_key))
        result.append(
            {
                "card": None,
                "kind": "open",
                "actions": [
                    {
                        "type": "open_card",
                        "prs": sorted(listed),
                        "priority": priority,
                        "text": first_message(cfg, listed),
                    }
                ],
            }
        )
    return result


def _fmt_ts(ts):
    return f"{ts:.6f}"


def _recent(now, ts):
    return ts is not None and now - ts < RESEND_SECONDS


def _alert(ctx, card, key, prs=(), silent=False, since=0.0):
    """An alert action, once per key (for the end commands once per end epoch: only alerts after `since` count)."""
    if not ctx.cfg.get("alert"):
        return None
    if key != "watchdog" and key in card.alert_keys(since):
        return None
    if key == "watchdog":
        text = alert_watchdog_text(ctx.cfg, prs)
    else:
        text = alert_command_text(ctx.cfg, key, silent)
    return {"type": "alert", "key": key, "prs": sorted(prs), "text": text}


def _resume(ctx, card):
    """The next step of a card that Severino has not confirmed and labelled yet, as a list of 0 or 1 actions, with
    an alert after the third attempt. The next step needs Severino's answer, so only one is planned."""
    cfg, now = ctx.cfg, ctx.now
    priority = card_priority(card, ctx)
    if not card.confirmed:
        attempts = len(card.priority_answers) + len(card.converts)
        # A person's Severino command counts as an attempt for the resend gap only: its create may still be
        # running, so a step must not land inside it. It is never one of Hob-bot's `attempts`.
        last_attempt = max(
            [t for t, _ in card.priority_answers + card.converts] + card.mentions or [None], key=lambda t: t or 0
        )
        newest_answer = max([t for t, _ in card.priority_answers] or [0])
        # The mention that makes a help the person's starts after Severino's newest message before Hob-bot's answer.
        floor = max([t for t in card.sev_msgs if t < newest_answer] or [0])
        # Help text after the newest answer: the thread already has a task, so only the convert can confirm it.
        # Severino also posts help for a person (`@severino help`, a bare mention), so a help counts only when
        # Hob-bot answered before it and nobody else mentioned Severino since Severino's newest message before
        # that answer (a mention just before the answer gets its help just after it).
        helped = [
            t for t in card.helps if t > newest_answer > 0 and not any(floor < m < t for m in card.mentions)
        ]
        lost = [t for t in card.no_pending + helped if not any(c > t for c, _ in card.converts)]
        # Severino's "aguardando prioridade" reply to a convert asks for the priority again, like its prompt.
        asked = [t for t in card.asks + card.waiting_replies if not any(a > t for a, _ in card.priority_answers)]
        step = None
        if lost:
            step = {"type": "convert", "priority": priority, "text": cmd_convert(cfg, priority)}
        elif asked:
            step = {"type": "priority_answer", "priority": priority, "text": cmd_priority(cfg, priority)}
        elif attempts:
            # The last attempt got no confirmation and no "Nenhuma tarefa pendente": Severino lost the event or
            # answered with an error. Repeat that attempt after the resend gap; an answer that finds no pending
            # task, or finds a thread that already has a task (the help text), makes Severino say so, which then
            # leads to the convert.
            newest_convert = max([t for t, _ in card.converts] or [0])
            if newest_convert > newest_answer:
                step = {"type": "convert", "priority": priority, "text": cmd_convert(cfg, priority)}
            else:
                step = {"type": "priority_answer", "priority": priority, "text": cmd_priority(cfg, priority)}
        elif now - card.ts > ctx.busy:
            # Severino never answered the first message: no attempt was made and there is no Map task.
            if _recent(now, last_attempt):
                return []  # a person's Severino command may still be creating the task
            alert = _alert(ctx, card, "create", silent=True)
            return [alert] if alert else []
        if step is None or _recent(now, last_attempt):
            return []
        if attempts >= MAX_ATTEMPTS:
            alert = _alert(ctx, card, "create")
            return [alert] if alert else []
        return [step]
    if not card.labelled:
        if len(card.labels) >= MAX_ATTEMPTS:
            alert = _alert(ctx, card, "label")
            return [alert] if alert else []
        if _recent(now, max(card.labels) if card.labels else None):
            return []
        return [{"type": "label", "text": cmd_label(cfg)}]
    return []


def _plan_card(ctx, card, is_target, ready):
    cfg = ctx.cfg
    if card.kind == "new" and not (card.confirmed and card.labelled):
        return _resume(ctx, card)
    if card.kind == "legacy" and not (card.confirmed and card.labelled):
        return []  # a legacy card is never resumed or ended before Severino has finished with it

    closes, merges, reopens = [], [], []
    states = {}
    for n in sorted(card.members):
        member, st = card.members[n], ctx.state(card, n)
        states[n] = st
        if st == "merged" and member.state != "merged":
            merges.append(line_merged(cfg, n))
        elif st == "closed" and member.state == "open":
            known = ctx.known.get(n) or {}
            closes.append(line_closed(cfg, n, ctx.superseded_by(card, n), bool(known.get("by_dependabot"))))
        elif st == "open" and member.state in ("closed", "merged"):
            reopens.append(line_reopened(cfg, n))

    joined = []
    if is_target and card.kind == "new":
        for n in ready:
            if n not in card.members:
                joined.append(n)
                states[n] = "open"
    marked = []  # members that stay on the card but are tracked-only without their marker line
    if card.kind == "new":
        for n, member in sorted(card.members.items()):
            if states.get(n) == "open" and not member.tracked_only and ctx.tracked(card, n):
                marked.append(n)
    join_lines = []
    for n in sorted(set(joined) | set(marked)):
        tracked = n in ctx.readopt and not card.tags_of(n) or n in marked
        join_lines.append(line_joined(cfg, n, (ctx.open.get(n) or {}).get("priority", "medium"), tracked))

    # The record after this sweep's update, for the pending and the end.
    def tracked_now(n):
        return n in marked or (n in card.members and ctx.tracked(card, n)) or (n in joined and n in ctx.readopt)

    actions = []
    lines = closes + merges + reopens + join_lines
    end = _plan_end(ctx, card, is_target, states, bool(lines))
    update_prs = sorted(
        {int(m.group(1)) for line in lines for m in [_pull_link_re(cfg["repo"]).search(line)] if m}
    )
    end_line = end["end_line"] if end and end["post_line"] else None
    if lines or end_line:
        compose = "\n".join(lines)
        actions.append(
            {"type": "update", "lines": lines, "end_line": end_line, "prs": update_prs, "text": compose}
        )

    if card.kind == "new" and is_target:  # an older live card gets only its lines and its end
        actions += _plan_tag(ctx, card, states, joined, tracked_now)
        actions += _plan_alerts(ctx, card, states, tracked_now)
    if end:
        actions += end["actions"]
    return actions


def _plan_end(ctx, card, is_target, states, has_lines):
    cfg, now = ctx.cfg, ctx.now
    if not card.members:
        return None
    if any(st is None or st == "open" for st in states.values()):
        return None
    if card.kind == "new":
        # A replacement joins a repository card, never a legacy one, so only a repository card waits for it.
        for n in card.members:
            sup = ctx.superseded_by(card, n)
            if sup and sup in ctx.open:
                return None
    last_close = max(ctx.closed_at(card, n) for n in card.members)
    if ctx.quiet and now - last_close < ctx.quiet:
        return None
    if is_target and ctx.unplaced:
        return None
    merged = any(st == "merged" for st in states.values())
    command = "done" if merged else "delete"
    # An end epoch starts with the card's last member event: its end line, commands and alerts count from there.
    epoch = card.last_event_ts
    if command == "done" and card.kind == "new" and not card.assigned:
        # Severino refuses `done` on a card nobody owns. Noro assigns the card on any of the three tags even when
        # no PR is open, so tag first; `delete` needs no owner (Severino's delete handler never reads the
        # assignee), so an all-closed card is deleted without a tag.
        owner = _plan_owner_tag(ctx, card, epoch)
        if owner is not None:
            return {"actions": owner, "end_line": None, "post_line": False}
    end_line_text = END_DONE if merged else END_DELETE
    current = [ts for ts, kind in card.end_lines if kind == command and ts >= epoch]
    post_line = not current or has_lines
    actions = []
    since = max(epoch, card.end_floor)
    commands = [ts for ts in card.end_commands if ts > since]
    attempts = len(commands)
    if attempts >= MAX_ATTEMPTS:
        alert = _alert(ctx, card, command, since=since)
        if alert:
            actions.append(alert)
        return {"actions": actions, "end_line": end_line_text, "post_line": False} if actions else None
    if not post_line and _recent(now, max(card.end_commands) if card.end_commands else None):
        return None
    actions.append(
        {
            "type": "end",
            "command": command,
            "text": cmd_end(cfg, command),
            "members": sorted(card.members),
            "check_unplaced": bool(is_target),
            "placed_elsewhere": sorted(ctx.placed - set(card.members)),
            "attempt": attempts + 1,
        }
    )
    return {"actions": actions, "end_line": end_line_text, "post_line": post_line}


def _plan_owner_tag(ctx, card, epoch):
    """The tag that gets an unowned card assigned before its `done`: [] while waiting, a one-tag list to send, or
    None once the attempts of this end epoch are used up (the end then goes on and its alert tells people)."""
    tags = [t for t in card.tags if t.ts > epoch]
    if len(tags) >= MAX_ATTEMPTS:
        return None
    if tags and ctx.now - max(t.ts for t in tags) < ctx.busy:
        return []
    kind = "retry" if card.tags else "first"
    members = sorted(card.members)
    normal = [n for n in members if not ctx.tracked(card, n)]
    prs = (normal or members)[: ctx.batch_max]
    return [{"type": "tag", "kind": kind, "prs": prs, "text": tag_text(ctx.cfg, kind, prs, card.key)}]


def _gate(ctx, card, states, alerted):
    """Why the card may not be tagged now: busy | batch-open | paused | "" (it may)."""
    now = ctx.now
    if card.status in PAUSED:
        return "paused"
    if card.status == "IN PROGRESS":
        moved = card.last_move("IN PROGRESS")
        if moved is not None and now - moved < BUSY_HARD_HOURS * 3600:
            return "busy"
    if card.tags:
        last = max(card.tags, key=lambda t: t.ts)
        if now - last.ts < ctx.busy:
            reviewer = ctx.cfg.get("reviewer")
            waiting = [
                n
                for n in last.prs
                if states.get(n) == "open" and n not in alerted and (not reviewer or not card.has_progress(n))
            ]
            to_review = card.last_move("TO REVIEW")
            if waiting and not (to_review is not None and to_review > last.ts):
                return "batch-open"
    return ""


def _plan_tag(ctx, card, states, joined, tracked_now):
    cfg, now = ctx.cfg, ctx.now
    alerted = card.alerted()
    reviewer = cfg.get("reviewer")
    retry = []
    if reviewer:
        for n in sorted(card.members):
            if states.get(n) != "open" or tracked_now(n) or n in alerted:
                continue
            tags = card.tags_of(n)
            if len(tags) == 1 and now - tags[0].ts >= ctx.busy and not card.has_progress(n):
                retry.append(n)
    pending = [
        n
        for n in set(card.members) | set(joined)
        if states.get(n) == "open" and not tracked_now(n) and not card.tags_of(n)
    ]
    if not retry and not pending:
        return []
    if _gate(ctx, card, states, alerted):
        return []
    retry.sort(key=ctx.sort_key)
    pending.sort(key=ctx.sort_key)
    batch = (retry + pending)[: ctx.batch_max]
    if not card.tags:
        kind = "first"
    elif not [n for n in batch if n in pending]:
        kind = "retry"
    else:
        kind = "later"
    return [{"type": "tag", "kind": kind, "prs": batch, "text": tag_text(cfg, kind, batch, card.key)}]


def _plan_alerts(ctx, card, states, tracked_now):
    cfg, now = ctx.cfg, ctx.now
    if not cfg.get("reviewer") or not cfg.get("alert"):
        return []
    alerted = card.alerted()
    stuck = []
    for n in sorted(card.members):
        if states.get(n) != "open" or tracked_now(n) or n in alerted:
            continue
        tags = card.tags_of(n)
        if len(tags) >= 2 and now - tags[-1].ts >= ctx.busy and not card.has_progress(n):
            stuck.append(n)
    if not stuck:
        return []
    stuck = fit_prs(lambda prs: alert_watchdog_text(cfg, prs), stuck)  # the rest are alerted at the next sweep
    return [_alert(ctx, card, "watchdog", stuck)]


def compose_update(action, include_end=True):
    """The text of one update message: the lines, then the end line when `include_end` and the plan has one."""
    lines = list(action["lines"])
    if include_end and action.get("end_line"):
        lines.append(action["end_line"])
    return "\n".join(lines)


def end_still_valid(action, fresh_open_numbers, check_unplaced=None):
    """The pre-end re-read: `fresh_open_numbers` are the open Dependabot PRs read again just before the end line.
    The end holds only when no member is open and, for the target card, no open PR exists outside the card that is
    not placed on another live card."""
    fresh = set(fresh_open_numbers)
    members = set(action["members"])
    if fresh & members:
        return False
    check = action["check_unplaced"] if check_unplaced is None else check_unplaced
    # PRs that sit open on another live card (a legacy card, an older repository card) never block this end: the
    # plan did not count them as unplaced either.
    elsewhere = set(action.get("placed_elsewhere") or ())
    if check and fresh - members - elsewhere:
        return False
    return True


def action_summary(action):
    """One log line for an action: the type and PR numbers only, never Slack text."""
    parts = [str(action["type"])]
    for key in ("kind", "command", "key", "priority", "attempt"):
        if key in action:
            parts.append(f"{key}={action[key]}")
    if action.get("prs"):
        parts.append("prs=" + ",".join(f"#{n}" for n in action["prs"]))
    if action["type"] == "update":
        parts.append(f"lines={len(action['lines'])}")
        if action.get("end_line"):
            parts.append("end_line=yes")
    return " ".join(parts)


# =============================================================================================================
# LAYER 3: collect, execute, main
# =============================================================================================================

GH_API = "https://api.github.com"
GH_PER_PAGE = 100
GH_MAX_PAGES = 30
DEPENDABOT_LOGIN = "dependabot[bot]"
DEPENDABOT_ID = 49699333
HISTORY_LIMIT = 200
HISTORY_PAGES = 50
POLL_SECONDS = 3
POST_GAP_SECONDS = 2
WAIT_SECONDS = 60  # each wait for Severino (priority prompt, task created, label, end answer)
RATE_LIMIT_BUDGET = 300
SUPERSEDED = re.compile(r"Superseded by #([0-9]{1,9})\.?")
USER_ID = re.compile(r"[UW][A-Z0-9]{2,}")
GROUP_ID = re.compile(r"S[A-Z0-9]{2,}")
CHANNEL_ID = re.compile(r"[CG][A-Z0-9]{8,}")
CHANNEL_NAME = re.compile(r"#[a-z0-9][a-z0-9._-]{0,79}")
USER_NAME = re.compile(r"@[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
GROUP_NAME = USER_NAME
REPO_NAME = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
LABEL_NAME = re.compile(r"[a-z][a-z0-9-]{0,39}")
BRANCH_NAME = re.compile(r"[A-Za-z0-9._/-]{0,100}")

# Injectable for the tests.
monotonic = time.monotonic
clock = time.time


def log(message):
    print(message, flush=True)


def _safe(text):
    """A Slack or GitHub error code reduced to characters that are safe in a public log."""
    return re.sub(r"[^A-Za-z0-9_.:-]", "_", str(text))[:80]


# urllib wraps only what h.request() raises; getresponse() and read() can raise these too.
TRANSPORT_ERRORS = (
    urllib.error.URLError, TimeoutError, ValueError, http.client.HTTPException, ConnectionError, ssl.SSLError, OSError,
)


def http_post(method, token, params):
    """Call one Web API method (form-encoded) and return Slack's JSON answer. A transport failure becomes an
    `ok: false` answer."""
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
    except TRANSPORT_ERRORS as exc:
        return {"ok": False, "error": f"request_failed: {type(exc).__name__}"}


# ----------------- GitHub -----------------


def gh_get(token, path, params=None):
    """GET one GitHub REST route and return its JSON. Any failure is a SweepError whose text carries no content."""
    query = ("?" + urllib.parse.urlencode(params)) if params else ""
    req = urllib.request.Request(
        GH_API + path + query,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "dependabot-repo-card",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 (fixed https URL)
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise SweepError(f"GitHub refused a read (HTTP {exc.code}).") from None
    except TRANSPORT_ERRORS:
        raise SweepError("GitHub read failed (network error or malformed answer).") from None


def gh_pages(token, path, params, stop=None):
    """Every item of a paginated list route; `stop(item)` ends the walk before that item."""
    items = []
    for page in range(1, GH_MAX_PAGES + 1):
        chunk = gh_get(token, path, dict(params, per_page=str(GH_PER_PAGE), page=str(page)))
        if not isinstance(chunk, list):
            raise SweepError("GitHub answered with an unexpected shape.")
        for item in chunk:
            if stop and stop(item):
                return items
            items.append(item)
        if len(chunk) < GH_PER_PAGE:
            return items
    too_long = ListTooLong(f"GitHub list is longer than {GH_MAX_PAGES} pages.")
    too_long.items = items  # what was read before the cap, for a caller that tolerates the overflow
    raise too_long


def iso_epoch(value):
    try:
        return float(calendar.timegm(time.strptime(value, "%Y-%m-%dT%H:%M:%SZ")))
    except (TypeError, ValueError):
        raise SweepError("GitHub answered with an invalid timestamp.") from None


def is_bot_author(user):
    return (
        isinstance(user, dict)
        and user.get("login") == DEPENDABOT_LOGIN
        and user.get("id") == DEPENDABOT_ID
        and user.get("type") == "Bot"
    )


def is_dependabot_pr(pr, repo):
    """Author dependabot[bot] (id 49699333, type Bot), head and base in this repository."""
    if not isinstance(pr, dict) or not is_bot_author(pr.get("user")):
        return False
    want = repo.lower()
    for side in ("head", "base"):
        full = ((pr.get(side) or {}).get("repo") or {}).get("full_name") or ""
        if full.lower() != want:
            return False
    return True


def collect_github(cfg, now):
    """(gh, closed): the open Dependabot PRs with their priority, and the Dependabot PRs closed within the
    lookback window. `gh["known"]` is filled later by `collect_known`. Titles and bodies are never read."""
    token, repo = cfg["github_token"], cfg["repo"]
    opened = []
    for pr in gh_pages(token, f"/repos/{repo}/pulls", {"state": "open"}):
        if not is_dependabot_pr(pr, repo):
            continue
        base_ref = (pr.get("base") or {}).get("ref") or ""
        vub = cfg["version_updates_branch"]
        message = ""
        if not (vub and base_ref != vub):
            sha = (pr.get("head") or {}).get("sha") or ""
            if not re.fullmatch(r"[0-9a-f]{40}", sha):
                raise SweepError("A Dependabot pull request has no valid head commit.")
            cache = cfg.setdefault("commit_messages", {})  # by head SHA: one read per commit in a run
            if sha not in cache:
                commit = gh_get(token, f"/repos/{repo}/commits/{sha}")
                cache[sha] = ((commit or {}).get("commit") or {}).get("message") or ""
            message = cache[sha]
        priority, _ = priority_for(base_ref, vub, message)
        opened.append(
            {"number": int(pr["number"]), "priority": priority, "created_at": iso_epoch(pr.get("created_at"))}
        )
    cutoff = now - cfg["closed_lookback_hours"] * 3600

    def older(pr):
        return iso_epoch(pr.get("updated_at")) < cutoff

    # Outsiders can fill the closed list (every PR of any author counts), so an overflow is tolerated: the Dependabot
    # PRs read so far are kept and the history scan later covers its whole window.
    truncated = False
    try:
        pulls = gh_pages(
            token, f"/repos/{repo}/pulls", {"state": "closed", "sort": "updated", "direction": "desc"}, stop=older
        )
    except ListTooLong as overflow:
        pulls, truncated = overflow.items, True
        log("::warning::The closed pull request list is longer than the read cap; reading the Slack window in full.")
    closed = []
    for pr in pulls:
        if is_dependabot_pr(pr, repo):
            closed.append({"number": int(pr["number"]), "created_at": iso_epoch(pr.get("created_at"))})
    gh = {"open": sorted(opened, key=lambda p: p["number"]), "known": {}}
    if truncated:
        gh["closed_truncated"] = True
    return gh, closed


def open_numbers(cfg):
    """The numbers of the open Dependabot PRs, read again (the pre-end re-read)."""
    repo = cfg["repo"]
    pulls = gh_pages(cfg["github_token"], f"/repos/{repo}/pulls", {"state": "open"})
    return [int(p["number"]) for p in pulls if is_dependabot_pr(p, repo)]


def collect_known(cfg, gh, threads):
    """Fill gh["known"] for the live-card members that the record says are open or closed but that are not in the
    open list: merged or closed, who closed them, and which Dependabot PR replaced them (a member already recorded
    closed gets only its pulls/N read)."""
    open_numbers_ = [p["number"] for p in gh["open"]]
    threads = [t for t in threads if not t.get("unreadable")]
    gh["known"] = lookup_known(
        cfg, members_to_lookup(cfg, threads, open_numbers_), recorded_closed_members(cfg, threads, open_numbers_)
    )


def lookup_known(cfg, numbers, recorded_closed=frozenset()):
    """{number: facts} for the given PRs. One read open since the open list was taken is recorded as
    {"state": "open", ...}: the plan treats it as open, so it blocks the end (do not filter those entries out).
    A number in `recorded_closed` (its close line is already in the record) is read through pulls/N only: the record supplies
    the supersede and who closed it, so no comment or event page of it is ever read."""
    token, repo = cfg["github_token"], cfg["repo"]
    known = {}
    for number in numbers:
        pull = gh_get(token, f"/repos/{repo}/pulls/{number}")
        if not isinstance(pull, dict):
            continue
        if pull.get("state") == "open":  # reopened since the open list was read: GitHub's newer fact wins
            known[number] = {"state": "open", "closed_at": None, "superseded_by": None, "by_dependabot": False}
            continue
        if pull.get("merged_at"):
            known[number] = {
                "state": "merged",
                "closed_at": iso_epoch(pull["merged_at"]),
                "superseded_by": None,
                "by_dependabot": False,
            }
            continue
        superseded_by, by_dependabot = None, False
        if number not in recorded_closed:
            try:
                for comment in gh_pages(token, f"/repos/{repo}/issues/{number}/comments", {}):
                    body = (comment.get("body") or "").strip()
                    match = SUPERSEDED.fullmatch(body) if is_bot_author(comment.get("user")) else None
                    if match and int(match.group(1)) != number:
                        candidate = int(match.group(1))
                        other = gh_get(token, f"/repos/{repo}/pulls/{candidate}")
                        if is_dependabot_pr(other, repo):
                            superseded_by = candidate
                closes = [
                    e for e in gh_pages(token, f"/repos/{repo}/issues/{number}/events", {}) if e.get("event") == "closed"
                ]
                by_dependabot = bool(closes) and is_bot_author(closes[-1].get("actor"))
            except ListTooLong:
                # Anyone can comment on a closed public PR: a flood must not stop the sweep. Plain close line.
                log(f"::warning::PR #{number}: too many comments or events to read; closed without a supersede.")
                superseded_by, by_dependabot = None, False
        known[number] = {
            "state": "closed",
            "closed_at": iso_epoch(pull.get("closed_at")),
            "superseded_by": superseded_by,
            "by_dependabot": by_dependabot,
        }
    return known


# ----------------- Slack (read) -----------------


def slack_call(cfg, method, params, what):
    """One Web API call, waiting out rate limits (Retry-After) up to RATE_LIMIT_BUDGET."""
    waited = 0
    while True:
        answer = http_post(method, cfg["slack_token"], params)
        if answer.get("ok"):
            return answer
        error = answer.get("error", "unknown")
        if error == "ratelimited":
            delay = max(1, answer.get("retry_after") or POLL_SECONDS)
            if waited + delay > RATE_LIMIT_BUDGET:
                raise SweepError(f"Slack kept rate-limiting {what} ({waited}s waited).")
            waited += delay
            sleep(delay)
            continue
        raise SweepError(f"Slack refused {what}: {_safe(error)}.")


def slack_pages(cfg, method, params, key, what, limit="200"):
    cursor = ""
    for _ in range(HISTORY_PAGES):
        page = dict(params, limit=limit)
        if cursor:
            page["cursor"] = cursor
        answer = slack_call(cfg, method, page, what)
        yield from answer.get(key) or []
        cursor = (answer.get("response_metadata") or {}).get("next_cursor") or ""
        if not cursor:
            return
    raise ListTooLong(f"Slack list {what} is longer than {HISTORY_PAGES} pages.")


def resolve_channel(cfg):
    value = cfg["channel"]
    if not value.startswith("#"):
        return value
    name = value[1:].lower()
    params = {"types": "public_channel,private_channel", "exclude_archived": "true"}
    for item in slack_pages(cfg, "conversations.list", params, "channels", "listing channels", "1000"):
        if (item.get("name") or "").lower() == name:
            return item["id"]
    raise SweepError("The channel was not found: it does not exist, is archived, or the bot is not a member.")


def resolve_user(cfg, value, what):
    """A user id passes through; @name is looked up in users.list by its exact Slack handle only (never by display
    or real name, which any member can set); deleted users are skipped."""
    if not value or not value.startswith("@"):
        return value
    name = value[1:].lower()
    for user in slack_pages(cfg, "users.list", {}, "members", f"listing users for {what}", "1000"):
        if not user.get("deleted") and (user.get("name") or "").lower() == name:
            return user["id"]
    raise SweepError(f"The {what} handle is unknown: set its user id instead.")


def resolve_group(cfg, value):
    """A user group id passes through (no call); @handle is looked up in usergroups.list by its exact Slack handle
    only (never by name or description, which carry free text); disabled groups are skipped."""
    if not value or not value.startswith("@"):
        return value
    handle = value[1:].lower()
    try:
        answer = slack_call(cfg, "usergroups.list", {}, "listing user groups for the alert")
    except SweepError as exc:
        if "missing_scope" in str(exc):
            raise SweepError(
                "Slack lacks the usergroups:read scope to resolve the alert handle: "
                "add it or set the user group id (S...) instead."
            ) from None
        raise
    for group in answer.get("usergroups") or []:
        if not group.get("date_delete") and (group.get("handle") or "").lower() == handle:
            group_id = group.get("id") or ""
            if not GROUP_ID.fullmatch(group_id):
                raise SweepError(
                    "The alert handle matched a user group with an unexpected id: set the user group id (S...) instead."
                )
            return group_id
    raise SweepError("The alert handle is unknown: set the user group id (S...) instead.")


def setup_slack(cfg):
    """Hob-bot's own id, the channel id and the ids behind @names (agent, reviewer, alert group). Reads only."""
    auth = slack_call(cfg, "auth.test", {}, "auth.test")
    if not auth.get("user_id"):
        raise SweepError("Slack auth.test returned no user id.")
    cfg["hob"] = auth["user_id"]
    cfg["channel_id"] = resolve_channel(cfg)
    cfg["agent"] = resolve_user(cfg, cfg["agent_input"], "agent")
    cfg["reviewer"] = resolve_user(cfg, cfg["reviewer_input"], "reviewer")
    cfg["alert"] = resolve_group(cfg, cfg["alert_input"])


def read_history(cfg, stop_before, now, anchored=True):
    """Card roots, newest first, from conversations.history paged without `oldest`. Inside the window
    (now - history_days) every card root is kept; past it only this repository's new-format roots, so a live card
    older than history-days is still found. Stops when (a) the two newest new-format roots are seen and the scan has
    passed `stop_before` (the target and the card before it, which tracked-only re-adoption reads), (b) the scan is
    past the window and one new-format root was seen, (c) the cursor ends, or (d) HISTORY_PAGES is reached.
    With no PR to anchor the scan (`anchored` False) only a live card matters, so the scan also stops at the window
    start, or at the first new-format root older than `stop_before`, and the page-cap warnings stay silent."""
    window_start = now - cfg["history_days"] * 86400
    roots, cursor, seen_new, seen_past = [], "", 0, 0
    for _ in range(HISTORY_PAGES):
        params = {"channel": cfg["channel_id"], "limit": str(HISTORY_LIMIT)}
        if cursor:
            params["cursor"] = cursor
        answer = slack_call(cfg, "conversations.history", params, "reading the channel history")
        messages = answer.get("messages") or []
        for message in messages:
            kind, _ = classify_root(cfg, message)
            if kind and (kind == "new" or _ts(message) >= window_start):
                roots.append(message)
                seen_new += kind == "new"
                if kind == "new" and _ts(message) < stop_before:
                    seen_past += 1
        if messages:
            floor = min(_ts(m) for m in messages)
            if not anchored and (seen_past or floor < window_start):
                return roots
            if seen_new >= 2 and floor < stop_before:
                return roots
            if seen_new >= 1 and floor < window_start:
                return roots
        cursor = (answer.get("response_metadata") or {}).get("next_cursor") or ""
        if not cursor:
            if anchored and stop_before < window_start and seen_new < 2:
                log("::warning::The history window (history-days) ended before the stop rule was met.")
            return roots
    if not anchored:
        return roots
    if not seen_new:
        log(f"::warning::No repository card was found within {HISTORY_PAGES} pages of channel history.")
    log(f"::warning::The channel history was cut at {HISTORY_PAGES} pages.")
    return roots


def read_thread(cfg, root_ts):
    """Every message of one thread, the root first."""
    return list(
        slack_pages(
            cfg,
            "conversations.replies",
            {"channel": cfg["channel_id"], "ts": root_ts},
            "messages",
            "reading a thread",
        )
    )


def read_replies(cfg, root_ts):
    return [m for m in read_thread(cfg, root_ts) if m.get("ts") != root_ts]


def collect_slack(cfg, stop_before, now, anchored=True):
    threads = []
    for root in read_history(cfg, stop_before, now, anchored):
        try:
            replies = [] if root.get("reply_count") == 0 else read_replies(cfg, root["ts"])
        except ListTooLong:
            # Anyone in the channel can flood a thread: it fails alone. An ended card is dropped; a live one is kept
            # unreadable (its PRs count as placed, nothing is planned for it, and the sweep counts it as failed).
            card = parse_thread(cfg, {"root": root, "replies": []})
            if card is not None and not card.terminal:
                log("::warning::A card thread is longer than the page cap; its card is skipped.")
                threads.append({"root": root, "replies": [], "unreadable": True})
            continue
        threads.append({"root": root, "replies": replies})
    return threads


class Snapshot:
    """The one full read of a sweep. `replan(root_ts)` plans again from it after reading only what one card's writes
    depend on: that card's own thread and the lookups of its members (nothing for the entry that
    opens a card). The open-PR list, the channel
    history and the other threads are not read again; a close re-reads the open list itself (`end_still_valid`)."""

    def __init__(self, cfg, gh, threads, now):
        self.cfg, self.gh, self.threads, self.now = cfg, gh, threads, now

    def plan(self):
        return plan(self.gh, self.threads, self.now, self.cfg)

    def replan(self, root_ts):
        cfg = self.cfg
        self.now = clock()
        if root_ts is None:  # the entry that opens a card has no thread yet
            return self.plan()
        index = next(
            (i for i, t in enumerate(self.threads) if abs(float(t["root"]["ts"]) - float(root_ts)) < 1e-6), None
        )
        ts = self.threads[index]["root"]["ts"] if index is not None else root_ts
        messages = read_thread(cfg, ts)
        root = next((m for m in messages if m.get("ts") == ts), None)
        if root is None:
            raise SweepError("The card's first message is gone.")
        thread = {"root": root, "replies": [m for m in messages if m is not root]}
        if index is None:
            self.threads.append(thread)
        else:
            self.threads[index] = thread
        numbers = members_to_lookup(cfg, [thread], [p["number"] for p in self.gh["open"]])
        for number in numbers:
            self.gh["known"].pop(number, None)
        open_now = [p["number"] for p in self.gh["open"]]
        self.gh["known"].update(lookup_known(cfg, numbers, recorded_closed_members(cfg, [thread], open_now)))
        return self.plan()


# ----------------- Execute -----------------


class Runner:
    """Posts the actions of a plan as Hob-bot. Every post waits POST_GAP_SECONDS after the previous one."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.posts = 0
        self.opened = 0
        self.person_mentioned = False
        self.newest_seen = 0.0
        self.failed = 0
        self.last_post = None
        self.allowed = {f"<@{cfg['severino']}>", f"<@{cfg['agent']}>"}
        if cfg.get("alert"):
            self.allowed.add(f"<!subteam^{cfg['alert']}>")

    def post(self, text, thread_ts=None, what="a message"):
        if not is_severino_safe(text, self.allowed):
            raise SweepError(f"Refused to post a text that Severino could misread ({what}).")
        if len(text) > MAX_TEXT:
            raise SweepError(f"Refused to post a text longer than {MAX_TEXT} characters ({what}).")
        if self.last_post is not None:
            wait = POST_GAP_SECONDS - (monotonic() - self.last_post)
            if wait > 0:
                sleep(wait)
        params = {
            "channel": self.cfg["channel_id"],
            "text": text,
            "unfurl_links": "false",
            "unfurl_media": "false",
        }
        if thread_ts:
            params["thread_ts"] = thread_ts
        answer = slack_call(self.cfg, "chat.postMessage", params, what)
        self.last_post = monotonic()
        if not answer.get("ts"):
            raise SweepError(f"Slack accepted {what} without a ts.")
        self.posts += 1
        return answer["ts"]

    def wait_severino(self, root_ts, after_ts, matches, step, soft=False, guard_help=False, seen=None):
        """The text of the first Severino reply after `after_ts` that `matches`; bounded by WAIT_SECONDS. With
        `guard_help`, a help text does not count once someone but Hob-bot and Severino mentioned Severino, after
        Severino's newest message at or before `after_ts` (Hob-bot's post) and before the help: Severino helps a
        person too (the rule `_resume` applies with `card.mentions`). `seen` is what the caller read before the
        post, `{"sev": [ts of Severino's messages], "mentions": [ts of the people's mentions], "newest": ts of the
        newest message}` (the parsed card, which pages correctly). The poll reads one small page from the older of
        `seen["newest"]` and `after_ts`, so what landed between that read and Hob-bot's post is not blind: those
        messages (at or before `after_ts`) only move the floor and set `mentioned`; a reply is matched only when it
        is after `after_ts`."""
        deadline = monotonic() + WAIT_SECONDS
        sev, hob = self.cfg["severino"], self.cfg.get("hob")
        after = float(after_ts)
        late_mention = False  # a person mentioned Severino after Hob-bot's post
        sev_seen = {t for t in (seen or {}).get("sev") or [] if t <= after}
        mention_seen = {t for t in (seen or {}).get("mentions") or [] if t <= after}
        read_mentions = set(mention_seen)  # the people's mentions the caller's plan read already counted
        self.person_mentioned = False  # a person mentioned Severino after the plan read (set when the wait returns)
        self.newest_seen = max([float((seen or {}).get("newest") or 0), after])  # newest message this wait has seen
        oldest = after_ts
        newest = (seen or {}).get("newest")
        if newest and float(newest) < after:
            oldest = _fmt_ts(float(newest))
        while True:
            answer = http_post(
                "conversations.replies",
                self.cfg["slack_token"],
                {"channel": self.cfg["channel_id"], "ts": root_ts, "oldest": oldest, "limit": "100"},
            )
            messages = []
            if answer.get("ok"):
                messages = answer.get("messages") or []
            elif answer.get("error") != "ratelimited":
                raise SweepError(f"Slack refused to read the thread: {_safe(answer.get('error', 'unknown'))}.")
            for message in messages:
                # The whole page first, so a person's mention that sits after the reply this wait returns on is
                # recorded too (`person_mentioned`), and the newest message seen is known to the caller.
                self.newest_seen = max(self.newest_seen, _ts(message))
                if message.get("user") not in (sev, hob) and mentions_severino(message.get("text") or "", sev):
                    if _ts(message) not in read_mentions:
                        self.person_mentioned = True
            for message in sorted(messages, key=_ts):
                text = message.get("text") or ""
                if _ts(message) <= after:
                    # Posted between the plan read and Hob-bot's post: it only moves the floor or sets `mentioned`.
                    if message.get("user") == sev:
                        sev_seen.add(_ts(message))
                    elif message.get("user") != hob and mentions_severino(text, sev):
                        mention_seen.add(_ts(message))
                    continue
                if message.get("user") == sev:
                    floor = max(sev_seen or [0.0])
                    mentioned = late_mention or any(floor < t <= after for t in mention_seen)
                    if guard_help and mentioned and SEV_HELP.match(text):
                        continue
                    if matches(text):
                        return text
                elif message.get("user") != hob and mentions_severino(text, sev):
                    late_mention = True
            if monotonic() >= deadline:
                if soft:
                    return None
                raise SweepError(f"Timed out after {WAIT_SECONDS}s waiting for Severino ({step}).")
            sleep(POLL_SECONDS)

    def person_mentioned_since_wait(self, root_ts):
        """One more read of the thread, from the newest message the last wait saw: True when someone but Hob-bot and
        Severino mentions Severino there (a person's answer that landed after the wait returned)."""
        answer = slack_call(
            self.cfg,
            "conversations.replies",
            {"channel": self.cfg["channel_id"], "ts": root_ts, "oldest": _fmt_ts(self.newest_seen), "limit": "100"},
            "reading the thread",
        )
        sev, hob = self.cfg["severino"], self.cfg.get("hob")
        return any(
            m.get("user") not in (sev, hob) and mentions_severino(m.get("text") or "", sev)
            for m in answer.get("messages") or []
        )

    def open_card(self, action, replan):
        """The Severino sequence of a new card; the re-plan then gives the update and tag. PRs cut from the first
        message join only when the re-plan finds them ready (quiet window and cap), otherwise in a later sweep."""
        cfg = self.cfg
        root = self.post(action["text"], None, "the card's first message")
        self.opened += 1
        log(f"card {root}: opened")
        last = root
        self.wait_severino(root, last, sev_asks, "the priority question")
        last = self.post(cmd_priority(cfg, action["priority"]), root, "the priority answer")
        reply = self.wait_severino(
            root, last, lambda t: bool(sev_confirmation(t)) or sev_no_pending(t), "the task creation"
        )
        if sev_no_pending(reply):
            raise SweepError("Severino did not take the priority answer; the next sweep recovers the card.")
        last = self.post(cmd_label(cfg), root, "the label")
        self.wait_severino(
            root, last, lambda t: sev_labelled_as(t, cfg["classification"]), "the label confirmation"
        )
        self.run_replanned(root, replan)

    def run_replanned(self, root, replan):
        """Plan again (one card's thread read fresh) and run the actions of this card only."""
        for entry in replan(root):
            if abs(float(entry["card"] or 0) - float(root)) < 1e-6:
                self.run_actions(root, entry["actions"])

    def resume_card(self, entry, replan):
        """Recover a card that Severino has not confirmed and labelled, like open_card: the step, the bounded wait
        for Severino's answer, the label and its answer, then the card's update and tag in the same sweep."""
        cfg, root = self.cfg, entry["card"]
        step = entry["actions"][0]
        if step["type"] in ("priority_answer", "convert"):
            last = self.post(step["text"], root, "the priority answer" if step["type"] == "priority_answer" else "the convert")
            convert = step["type"] == "convert"
            # Each step accepts the replies Severino really gives to it. A convert gets a confirmation or "waiting
            # for priority" (its handler never says "Nenhuma tarefa pendente": that is Severino answering a person's
            # priority word). A priority answer gets a confirmation, "Nenhuma tarefa pendente" or the help. Any other
            # reply may be Severino answering a person, so the wait goes on to "Tarefa criada".
            reply = self.wait_severino(
                root,
                last,
                (lambda t: bool(sev_confirmation(t) or SEV_PENDING.match(t)))
                if convert
                else (lambda t: bool(sev_confirmation(t) or sev_no_pending(t) or SEV_HELP.match(t))),
                "the task creation",
                guard_help=not convert,
                seen=entry.get("seen"),
            )
            helped = False
            if SEV_HELP.match(reply) and not convert:
                # The thread already has a task: the convert is what Severino confirms (or holds as pending).
                last = self.post(cmd_convert(cfg, step["priority"]), root, "the convert")
                reply = self.wait_severino(
                    root, last, lambda t: bool(sev_confirmation(t) or SEV_PENDING.match(t)), "the task creation"
                )
                convert = helped = True
            if SEV_PENDING.match(reply) and convert and helped:
                # This run already answered the priority and the first create may still be running, so a second
                # answer now could create a second task. The next sweep answers after the resend gap.
                raise SweepError("Severino is still creating the task; the next sweep recovers the card.")
            if SEV_PENDING.match(reply) and convert and (self.person_mentioned or self.person_mentioned_since_wait(root)):
                # A person mentioned Severino after the plan read: their priority answer may be creating the task
                # (Severino drops the pending entry only after the create returns), so a second answer could create
                # a second task. Like the help case, the next sweep reads the thread again.
                raise SweepError("A person mentioned Severino while the task was pending; the next sweep recovers the card.")
            if SEV_PENDING.match(reply) and convert:
                # The planned convert (its previous attempt is at least RESEND_SECONDS old, see _resume): Severino
                # still holds the pending task and wants the priority answer.
                last = self.post(cmd_priority(cfg, step["priority"]), root, "the priority answer")
                reply = self.wait_severino(
                    root, last, lambda t: bool(sev_confirmation(t)) or sev_no_pending(t), "the task creation"
                )
            if sev_no_pending(reply) or SEV_HELP.match(reply) or SEV_PENDING.match(reply):
                raise SweepError("Severino did not take the answer; the next sweep recovers the card.")
        last = self.post(cmd_label(cfg), root, "the label")
        self.wait_severino(root, last, lambda t: sev_labelled_as(t, cfg["classification"]), "the label confirmation")
        self.run_replanned(root, replan)

    def run_actions(self, card_ts, actions):
        end = next((a for a in actions if a["type"] == "end"), None)
        end_valid = None
        for action in actions:
            kind = action["type"]
            if kind == "update":
                include_end = False
                if end:
                    end_valid = end_still_valid(end, open_numbers(self.cfg))
                    include_end = end_valid
                for text in split_lines(compose_update(action, include_end)):
                    self.post(text, card_ts, "an update")
            elif kind == "end":
                if end_valid is None:
                    end_valid = end_still_valid(action, open_numbers(self.cfg))
                if not end_valid:
                    log(f"card {card_ts}: end skipped, a Dependabot PR is open again")
                    continue
                sent = self.post(action["text"], card_ts, "the end command")
                answer = self.wait_severino(card_ts, sent, lambda t: True, "the end answer", soft=True)
                log(f"card {card_ts}: {action['command']} {'answered' if answer is not None else 'unanswered'}")
            else:
                self.post(action["text"], card_ts, kind)


def execute(cfg, plans, replan):
    """Run the plan card by card (legacy first). A card stops at its first failure; the others go on. Every card
    after the first is planned again, with its own thread read fresh, before its first write; so is the first when
    it talks to Severino on a card Severino has not confirmed and labelled (a person's command may have landed
    since the read)."""
    runner = Runner(cfg)
    first = True
    for entry in plans:
        label = entry["card"] or "new"
        try:
            talks = entry["kind"] == "new" and entry["actions"][0]["type"] in ("priority_answer", "convert", "label")
            if not first or talks:
                fresh = [e for e in replan(entry["card"]) if e["card"] == entry["card"] and e["kind"] == entry["kind"]]
                entry = fresh[0] if fresh else None
            first = False
            if entry is None:
                log(f"card {label}: nothing left to do")
                continue
            if entry["kind"] == "open":
                runner.open_card(entry["actions"][0], replan)
            elif entry["kind"] == "new" and entry["actions"][0]["type"] in ("priority_answer", "convert", "label"):
                runner.resume_card(entry, replan)
            else:
                runner.run_actions(entry["card"], entry["actions"])
        except SweepError as exc:
            runner.failed += 1
            log(f"::warning::card {label} stopped: {exc}")
    return runner


# ----------------- Config and main -----------------


def read_config(env):
    def get(name, default=""):
        return (env.get(name) or default).strip()

    def number(name, default, low, high):
        raw = get(name, str(default))
        if not re.fullmatch(r"\d{1,6}", raw) or not low <= int(raw) <= high:
            raise SweepError(f"{name.lower().replace('_', '-')} must be an integer from {low} to {high}.")
        return int(raw)

    def shaped(name, pattern, hint, required=False):
        value = get(name)
        if not value and not required:
            return ""
        if not pattern.fullmatch(value):
            raise SweepError(f"{name.lower().replace('_', '-')} must be {hint}.")
        return value

    def pr_numbers(name, most):
        raw = get(name)
        if not raw:
            return frozenset()
        parts = [part.strip() for part in raw.split(",")]
        hint = f"up to {most} comma-separated pull request numbers, such as 142 or 121,142"
        if len(parts) > most or not all(re.fullmatch(r"[1-9][0-9]{0,8}", part) for part in parts):
            raise SweepError(f"{name.lower().replace('_', '-')} must be {hint}.")
        return frozenset(int(part) for part in parts)

    repo = get("GITHUB_REPOSITORY")
    if not REPO_NAME.fullmatch(repo):
        raise SweepError("GITHUB_REPOSITORY is missing or malformed.")
    if not get("SLACK_TOKEN") or not get("GH_TOKEN"):
        raise SweepError("slack-token and github-token are required.")
    dry = get("DRY_RUN", "false").lower()
    if dry not in ("true", "false"):
        raise SweepError("dry-run must be true or false.")
    channel = get("CHANNEL")
    if not (CHANNEL_ID.fullmatch(channel) or CHANNEL_NAME.fullmatch(channel)):
        raise SweepError("channel must be a channel id (C...) or a #name.")
    user_hint = "a user id (U...) or an @name"
    user_shape = re.compile(USER_ID.pattern + "|" + USER_NAME.pattern)
    group_shape = re.compile(GROUP_ID.pattern + "|" + GROUP_NAME.pattern)
    alert = shaped("ALERT", group_shape, "a user group id (S...) or an @handle, without <!subteam^>")
    return {
        "repo": repo,
        "slack_token": get("SLACK_TOKEN"),
        "github_token": get("GH_TOKEN"),
        "channel": channel,
        "agent_input": shaped("AGENT", user_shape, user_hint, required=True),
        "reviewer_input": shaped("REVIEWER", user_shape, user_hint),
        "alert_input": alert,
        "severino": shaped("SEVERINO", USER_ID, "a user id (U...)", required=True),
        "classification": shaped("CLASSIFICATION", LABEL_NAME, "a lowercase label such as security", required=True),
        "version_updates_branch": shaped("VERSION_UPDATES_BRANCH", BRANCH_NAME, "a branch name"),
        "batch_max": number("BATCH_MAX", BATCH_MAX, 1, 20),
        "quiet_minutes": number("QUIET_MINUTES", QUIET_MINUTES, 0, 1440),
        "busy_hours": number("BUSY_HOURS", BUSY_HOURS, 1, 72),
        "closed_lookback_hours": number("CLOSED_LOOKBACK_HOURS", 72, 1, 720),
        "history_days": number("HISTORY_DAYS", 90, 1, 365),
        "only_prs": pr_numbers("ONLY_PRS", 20),
        "dry_run": dry == "true",
    }


def log_only_prs(cfg, gh):
    """The test-run filter, in numbers only: the listed PRs, and each one that is not an open Dependabot PR."""
    only = sorted(cfg.get("only_prs") or ())
    if not only:
        return
    listed = ", ".join(f"#{n}" for n in only)
    log(f"only-prs: {listed} (other unplaced pull requests stay out of a card in this run)")
    opened = {p["number"] for p in gh["open"]}
    for n in only:
        if n not in opened:
            log(f"::notice::only-prs: #{n} is not an open Dependabot pull request of this repository; "
                "it opens or joins no card.")


def log_only_prs_skipped(cfg, gh, threads, now):
    """Two cases in which a listed PR opens or joins nothing in this run, in numbers only: it is already on a card,
    or it is re-adopted, no repository card is live and no normal ready PR can open one. A card whose thread could
    not be read counts the PRs named in its first message as placed. Any other case, such as the quiet window, logs
    nothing here."""
    only = sorted(cfg.get("only_prs") or ())
    if not only:
        return
    ctx = _context(gh, threads, now, cfg)
    ready = ctx.ready()
    alone = ctx.target is None and not any(n not in ctx.readopt for n in ready)
    for n in only:
        if n in ctx.placed:
            log(f"only-prs: #{n} is already on a card in this channel; it opens or joins nothing.")
        elif n in ctx.readopt and alone:
            log(f"only-prs: #{n} sits on a card a person ended; it never opens a card alone.")


def run(cfg):
    """One sweep. Returns (exit code, outputs)."""
    outputs = {"acted": "false", "posts": "0", "cards-opened": "0", "cards-failed": "0", "planned-actions": "0"}
    now = clock()
    gh, closed = collect_github(cfg, now)
    log(f"github: {len(gh['open'])} open and {len(closed)} recently closed Dependabot PR(s)")
    log_only_prs(cfg, gh)
    setup_slack(cfg)
    starts = [p["created_at"] for p in gh["open"]] + [c["created_at"] for c in closed]
    if gh.get("closed_truncated"):
        starts.append(now - cfg["history_days"] * 86400 + 86400)  # stop_before lands on the window start
    stop_before = (min(starts) if starts else now) - 86400
    threads = collect_slack(cfg, stop_before, now, anchored=bool(starts))
    collect_known(cfg, gh, threads)
    log(f"slack: {len(threads)} card thread(s)")
    unreadable = sum(1 for t in threads if t.get("unreadable"))
    snap = Snapshot(cfg, gh, threads, now)
    plans = snap.plan()
    log_only_prs_skipped(cfg, gh, threads, now)
    count = sum(len(e["actions"]) for e in plans)
    outputs["planned-actions"] = str(count)
    for entry in plans:
        for action in entry["actions"]:
            log(("dry-run " if cfg["dry_run"] else "plan ") + f"card={entry['card'] or 'new'} " + action_summary(action))
    outputs["cards-failed"] = str(unreadable)
    if cfg["dry_run"] or not plans:
        return (0 if cfg["dry_run"] or not unreadable else 1), outputs
    runner = execute(cfg, plans, snap.replan)
    outputs.update(
        {
            "acted": "true" if runner.posts else "false",
            "posts": str(runner.posts),
            "cards-opened": str(runner.opened),
            "cards-failed": str(runner.failed + unreadable),
        }
    )
    log(f"done: {runner.posts} post(s), {runner.opened} card(s) opened, {runner.failed} card(s) stopped")
    return (1 if runner.failed or unreadable else 0), outputs


def write_outputs(path, values):
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        for key, value in values.items():
            fh.write(f"{key}={value}\n")


def main():
    env = dict(os.environ)
    try:
        code, outputs = run(read_config(env))
    except SweepError as exc:
        log(f"::error::{exc}")
        write_outputs(env.get("GITHUB_OUTPUT"), {"acted": "false"})
        return 1
    write_outputs(env.get("GITHUB_OUTPUT"), outputs)
    return code


if __name__ == "__main__":
    sys.exit(main())
