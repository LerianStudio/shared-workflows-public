#!/usr/bin/env python3
"""Tests for the Dependabot repository card, in three layers.

Usage: python3 -I src/notify/dependabot-repo-card/test.py

1. and 2. Texts, priority rule, thread parser and plan: table tests of the pure core, which touches neither the
   network nor the clock. `Sim` is a tiny stand-in for the executor: it applies a plan to an in-memory Slack thread
   (Hob-bot's posts, a scripted Severino, a Noro who assigns the card on its first tag), so a sweep can be repeated
   and its second run compared with the first.
3. Collect and execute (from "Layer 3" below): the real `collect_*` and `execute` code against `World`, a fake
   GitHub and a fake Slack with a fake clock (`World.severino` picks how Severino answers).
"""
import contextlib
import http.client
import io
import os
import re
import ssl
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sweep  # noqa: E402

REPO = "LerianStudio/example"
HOB = "U0HOBBOT"
SEV = "U0SEVERINO"
AGENT = "U0NORO"
REV = "U0SARAH"
ALERT = "S0DEVOPS"
PERSON = "U0PERSON"
T0 = 1_766_400_000.0
MIN = 60
HOUR = 3600

CFG = {
    "repo": REPO,
    "hob": HOB,
    "severino": SEV,
    "agent": AGENT,
    "reviewer": REV,
    "alert": ALERT,
    "classification": "security",
    "batch_max": 5,
    "quiet_minutes": 20,
    "busy_hours": 2,
}
NO_PENDING = "Nenhuma tarefa pendente encontrada para definir prioridade. :error-win:"
ALLOWED = {f"<@{SEV}>", f"<@{AGENT}>", f"<!subteam^{ALERT}>"}


def url(n):
    return f"https://github.com/{REPO}/pull/{n}"


def link(n):
    return f"<{url(n)}|PR #{n}>"


def pr(n, created, priority="medium"):
    return {"number": n, "priority": priority, "created_at": created}


def gh_of(open_prs=(), known=None):
    return {"open": list(open_prs), "known": known or {}}


def closed(at, superseded_by=None, by_dependabot=False, state="closed"):
    return {"state": state, "closed_at": at, "superseded_by": superseded_by, "by_dependabot": by_dependabot}


def merged(at):
    return closed(at, state="merged")


class Sim:
    """One Slack channel with a scripted Severino. `clock` is the current time; every post advances it a second."""

    def __init__(self, clock=T0):
        self.clock = clock
        self.threads = {}
        self.sev_end = "ok"  # ok | reaction_fail | refuse
        self.noro_assigns = True  # Noro takes a card on its first tag, and Severino says so
        self.assigned = set()
        self.keys = 0
        self.colon = False  # Slack returns Severino's Unicode emoji in colon form

    # -- building --
    def _msg(self, user, text, **extra):
        ts = f"{self.clock:.6f}"
        self.clock += 1
        return dict(ts=ts, user=user, text=text, **extra)

    def root(self, text, user=HOB):
        msg = self._msg(user, text)
        self.threads[msg["ts"]] = {"root": msg, "replies": []}
        return msg["ts"]

    def reply(self, root, user, text):
        msg = self._msg(user, text)
        self.threads[root]["replies"].append(msg)
        return msg["ts"]

    def hob(self, root, text):
        return self.reply(root, HOB, text)

    def sev(self, root, text):
        if self.colon:
            for emoji, name in (("✅", ":white_check_mark:"), ("👤", ":bust_in_silhouette:"), ("📝", ":memo:")):
                text = text.replace(emoji, name)
        return self.reply(root, SEV, text)

    def react(self, root, name, user=SEV):
        self.threads[root]["root"].setdefault("reactions", []).append({"name": name, "users": [user]})

    def new_card(self, numbers, key="MAP-7", labelled=True, confirmed=True, priority="medium", assigned=True):
        root = self.root(sweep.first_message(CFG, numbers))
        self.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?\n\nEscolha uma opção:")
        self.hob(root, f"<@{SEV}> {priority}")
        if confirmed:
            self.sev(root, f"Tarefa criada ✅\n• <https://map.example/t/7|{key}>\n• Prioridade: Medium")
        if labelled:
            self.hob(root, f"<@{SEV}> label security")
            self.sev(root, f"<https://map.example/t/7|{key}> classificada como `security`.")
        if assigned and confirmed and labelled:
            self.assign(root, key)
        return root

    def assign(self, root, key="MAP-7"):
        """Noro takes the card: Severino's assignment reply."""
        return self.sev(root, f"<https://map.example/t/7|{key}> atribuída para: <@{AGENT}> 👤")

    def tag(self, root, numbers, kind="first", key="MAP-7"):
        return self.hob(root, sweep.tag_text(CFG, kind, numbers, key))

    def legacy_card(self, number, key="MAP-9"):
        root = self.root(
            f"<@{SEV}> bump foo from 1 to 2 <{url(number)}|PR #{number}>\n"
            "Opened by <https://github.com/apps/dependabot|dependabot[bot]>"
        )
        self.hob(root, f"<@{SEV}> medium")
        self.sev(root, f"Tarefa criada ✅\n• <https://map.example/t/9|{key}>")
        self.hob(root, f"<@{SEV}> label security")
        self.sev(root, f"<https://map.example/t/9|{key}> classificada como `security`.")
        return root

    def thread_list(self):
        return [dict(root=t["root"], replies=list(t["replies"])) for t in self.threads.values()]

    # -- planning and applying --
    def plan(self, gh):
        return sweep.plan(gh, self.thread_list(), self.clock, CFG)

    def sweep(self, gh):
        """What the executor does: plan, apply, and re-plan once when a card was opened. Returns the actions."""
        done = []
        for _ in range(2):
            plans = self.plan(gh)
            opened = False
            for entry in plans:
                opened = self._apply(entry, gh, done) or opened
            if not opened:
                break
        return done

    def _apply(self, entry, gh, done):
        root = entry["card"]
        opened = False
        for action in entry["actions"]:
            kind = action["type"]
            if kind == "open_card":
                root = self.root(action["text"])
                self.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
                self.hob(root, sweep.cmd_priority(CFG, action["priority"]))
                self.sev(root, "Tarefa criada ✅\n• <https://map.example/t/1|MAP-1>\n• Prioridade: Medium")
                self.hob(root, sweep.cmd_label(CFG))
                self.sev(root, "<https://map.example/t/1|MAP-1> classificada como `security`.")
                opened = True
            elif kind == "update":
                include_end = True
                end = next((a for a in entry["actions"] if a["type"] == "end"), None)
                if end and not sweep.end_still_valid(end, [p["number"] for p in gh["open"]]):
                    include_end = False
                text = sweep.compose_update(action, include_end)
                if text:
                    self.hob(root, text)
            elif kind == "end":
                if not sweep.end_still_valid(action, [p["number"] for p in gh["open"]]):
                    continue
                self.hob(root, action["text"])
                self._severino_end(root, action["command"])
            elif kind == "convert":
                self.hob(root, action["text"])
                self.sev(root, "Tarefa criada ✅\n• <https://map.example/t/1|MAP-1>")
            elif kind == "label":
                self.hob(root, action["text"])
                self.sev(root, "<https://map.example/t/1|MAP-1> classificada como `security`.")
            else:
                self.hob(root, action["text"])
                if kind == "tag" and self.noro_assigns and root not in self.assigned:
                    self.assigned.add(root)
                    self.assign(root)
            done.append((kind, action))
        return opened

    def _severino_end(self, root, command):
        if self.sev_end == "refuse":
            self.sev(root, "Não é possível fechar a task sem um responsável. :error-win:")
            return
        if command == "delete":
            self.sev(root, "O card <https://map.example/t/1|MAP-1> foi deletado :deleted:")
            if self.sev_end == "ok":
                self.react(root, "deleted")
        else:
            self.sev(root, "📝 *Resumo da atividade* <https://map.example/t/1|MAP-1>:\n\nok")
            if self.sev_end == "ok":
                self.react(root, "done-2")


def types(plans, kind=None):
    return [a["type"] for e in plans if kind in (None, e["kind"]) for a in e["actions"]]


def actions(plans, type_):
    return [a for e in plans for a in e["actions"] if a["type"] == type_]


class PriorityRule(unittest.TestCase):
    BLOCK = "Bumps foo.\n\nSigned-off-by: dependabot[bot]\n---\nupdated-dependencies:\n{records}\n...\n"

    def block(self, *types_):
        records = "\n".join(
            f"- dependency-name: dep{i}\n  dependency-type: direct:production\n  update-type: {t}"
            for i, t in enumerate(types_)
        )
        return self.BLOCK.format(records=records)

    def test_table(self):
        minor, patch, major = (f"version-update:semver-{x}" for x in ("minor", "patch", "major"))
        cases = [
            ("security branch other than the version-updates one is high", "main", "develop", "", ("high", "security update")),
            ("no version-updates branch configured never gives security", "main", "", self.block(patch), ("low", "update type")),
            ("patch only is low", "main", "main", self.block(patch), ("low", "update type")),
            ("minor and patch are low", "main", "main", self.block(minor, patch), ("low", "update type")),
            ("a major is medium", "main", "main", self.block(patch, major), ("medium", "update type")),
            ("an unknown update type is medium", "main", "main", self.block("version-update:semver-weird"), ("medium", "update type")),
            ("no block is medium", "main", "main", "just a message", ("medium", "update type")),
            ("an empty message is medium", "main", "main", "", ("medium", "update type")),
            ("an unclosed block is medium", "main", "main", "updated-dependencies:\n- dependency-name: a\n  update-type: version-update:semver-patch\n", ("medium", "update type")),
            ("a record without update type is medium", "main", "main", "updated-dependencies:\n- dependency-name: a\n- dependency-name: b\n  update-type: version-update:semver-patch\n...\n", ("medium", "update type")),
        ]
        for name, base, branch, message, want in cases:
            with self.subTest(name):
                self.assertEqual(sweep.priority_for(base, branch, message), want)

    def test_last_block_counts(self):
        message = self.block("version-update:semver-major") + "\n" + self.block("version-update:semver-patch")
        self.assertEqual(sweep.priority_for("main", "main", message)[0], "low")
        message = self.block("version-update:semver-patch") + "\n" + self.block("version-update:semver-major")
        self.assertEqual(sweep.priority_for("main", "main", message)[0], "medium")

    def test_crlf_lines(self):
        message = self.block("version-update:semver-patch").replace("\n", "\r\n")
        self.assertEqual(sweep.priority_for("main", "main", message)[0], "low")

    def test_max_priority(self):
        self.assertEqual(sweep.max_priority(["low", "high", "medium"]), "high")
        self.assertEqual(sweep.max_priority(["low"]), "low")
        self.assertEqual(sweep.max_priority([]), "medium")


class RootAndParsing(unittest.TestCase):
    def test_new_card_shape_is_exact(self):
        good = sweep.first_message(CFG, [140, 139])
        self.assertEqual(good.split("\n")[0], f"<@{SEV}> PRs do Dependabot em `{REPO}`: {link(139)}, {link(140)}")
        self.assertEqual(sweep.classify_root(CFG, {"user": HOB, "text": good}), ("new", [139, 140]))
        bad = [
            {"user": PERSON, "text": good},  # not Hob-bot
            {"user": HOB, "text": good.replace(REPO, "LerianStudio/other")},
            {"user": HOB, "text": good + "\nextra"},
            {"user": HOB, "text": good.split("\n")[0]},
            {"user": HOB, "text": good.replace("PRs do Dependabot em", "PRs em")},
        ]
        for message in bad:
            self.assertEqual(sweep.classify_root(CFG, message), (None, []), message["text"][:60])

    def test_legacy_shape(self):
        text = f"<@{SEV}> bump x <{url(5)}|PR #5>\nOpened by <https://github.com/apps/dependabot|dependabot[bot]>"
        self.assertEqual(sweep.classify_root(CFG, {"user": HOB, "text": text}), ("legacy", [5]))
        self.assertEqual(sweep.classify_root(CFG, {"user": PERSON, "text": text}), (None, []))
        self.assertEqual(sweep.classify_root(CFG, {"user": HOB, "text": text.replace("\nOpened by", "\nBy")}), (None, []))
        two = text + f" <{url(6)}|PR #6>"
        self.assertEqual(sweep.classify_root(CFG, {"user": HOB, "text": two}), (None, []))

    def test_record_status_and_confirmation(self):
        sim = Sim()
        root = sim.new_card([1, 2])
        sim.hob(root, f"{sweep.line_closed(CFG, 1, 2)}\n{sweep.line_merged(CFG, 2)}")
        sim.sev(root, "O card <https://map.example/t/7|MAP-7> foi movido para *IN PROGRESS* :hourglass-2:")
        card = sweep.parse_thread(CFG, sim.thread_list()[0])
        self.assertEqual(card.kind, "new")
        self.assertTrue(card.confirmed and card.labelled)
        self.assertEqual(card.key, "MAP-7")
        self.assertEqual((card.members[1].state, card.members[1].superseded_by), ("closed", 2))
        self.assertEqual(card.members[2].state, "merged")
        self.assertEqual(card.status, "IN PROGRESS")
        self.assertFalse(card.terminal)

    def test_terminal_detection(self):
        for how in ("done-2", "x", "deleted"):
            sim = Sim()
            root = sim.new_card([1])
            sim.react(root, how)
            self.assertTrue(sweep.parse_thread(CFG, sim.thread_list()[0]).terminal, how)
        replies = [
            "O card <https://map.example/t/7|MAP-7> foi deletado :deleted:",
            "O card `MAP-7` foi deletado :deleted:",
            "📝 *Resumo da atividade* <https://map.example/t/7|MAP-7>:\n\nx",
            "O card <https://map.example/t/7|MAP-7> foi movido para *DONE* :done-2:",
            "O card <https://map.example/t/7|MAP-7> foi movido para *CANCELED* :x:",
        ]
        for text in replies:
            sim = Sim()
            root = sim.new_card([1])
            sim.sev(root, text)
            self.assertTrue(sweep.parse_thread(CFG, sim.thread_list()[0]).terminal, text)
        sim = Sim()
        root = sim.new_card([1])
        sim.sev(root, "O card <https://map.example/t/7|MAP-7> foi movido para *TO REVIEW* :review:")
        self.assertFalse(sweep.parse_thread(CFG, sim.thread_list()[0]).terminal)

    def test_status_from_reactions_wins_over_moves(self):
        sim = Sim()
        root = sim.new_card([1])
        sim.sev(root, "O card <https://map.example/t/7|MAP-7> foi movido para *TO REVIEW* :review:")
        sim.react(root, "hourglass-2")
        self.assertEqual(sweep.parse_thread(CFG, sim.thread_list()[0]).status, "IN PROGRESS")
        sim.react(root, "blocked", user=PERSON)  # a person's reaction does not count
        self.assertEqual(sweep.parse_thread(CFG, sim.thread_list()[0]).status, "IN PROGRESS")

    def test_lookalikes_by_others_are_ignored(self):
        sim = Sim()
        root = sim.new_card([1, 2])
        sim.tag(root, [1, 2])
        # A person (and a non-reviewer) post text shaped like Hob-bot's lines, Severino's replies and progress.
        sim.reply(root, PERSON, sweep.line_merged(CFG, 1))
        sim.reply(root, PERSON, sweep.line_closed(CFG, 2))
        sim.reply(root, PERSON, "O card <https://map.example/t/7|MAP-7> foi deletado :deleted:")
        sim.reply(root, PERSON, "O card <https://map.example/t/7|MAP-7> foi movido para *IN PROGRESS*")
        sim.reply(root, PERSON, f"Resultado: A\n<{url(1)}|example#1> @ abc1234")
        sim.reply(root, AGENT, f"Resultado: A\n<{url(2)}|example#2> @ abc1234")
        sim.reply(root, PERSON, sweep.alert_command_text(CFG, "delete"))
        sim.reply(root, PERSON, f"<@{AGENT}> faça a triagem destes PRs do Dependabot de `{REPO}`: {url(1)}")
        card = sweep.parse_thread(CFG, sim.thread_list()[0])
        self.assertEqual([m.state for m in card.members.values()], ["open", "open"])
        self.assertFalse(card.terminal)
        self.assertEqual(card.status, "")
        self.assertFalse(card.has_progress(1) or card.has_progress(2))
        self.assertEqual(card.alerts, [])
        self.assertEqual(len(card.tags), 1)
        # A person's root that looks like a card is not a card either.
        sim.root(sweep.first_message(CFG, [3]), user=PERSON)
        self.assertEqual(len([c for c in (sweep.parse_thread(CFG, x) for x in sim.thread_list()) if c]), 1)

    def test_progress_needs_the_url_boundary(self):
        sim = Sim()
        root = sim.new_card([1, 12])
        sim.tag(root, [1, 12])
        sim.reply(root, REV, f"Resultado: B\n<{url(123)}|example#123> @ abc1234")  # #123 is not #12 or #1
        sim.reply(root, REV, f"Resultado: A\n{url(12)} @ abc1234")  # raw URL then space
        card = sweep.parse_thread(CFG, sim.thread_list()[0])
        self.assertTrue(card.has_progress(12))
        self.assertFalse(card.has_progress(1))
        sim.reply(root, REV, f"Resultado: A\n<{url(1)}|example#1> @ abc1234")
        self.assertTrue(sweep.parse_thread(CFG, sim.thread_list()[0]).has_progress(1))

    def test_pr_mudou_is_not_progress(self):
        sim = Sim()
        root = sim.new_card([1])
        sim.tag(root, [1])
        sim.reply(root, REV, f"O <{url(1)}|example#1> mudou durante a análise; não deixei review.")
        self.assertFalse(sweep.parse_thread(CFG, sim.thread_list()[0]).has_progress(1))

    def test_progress_before_the_last_tag_does_not_count(self):
        sim = Sim()
        root = sim.new_card([1])
        sim.tag(root, [1])
        sim.reply(root, REV, f"Resultado: A\n<{url(1)}|example#1> @ abc1234")
        sim.tag(root, [1], "retry")
        card = sweep.parse_thread(CFG, sim.thread_list()[0])
        self.assertFalse(card.has_progress(1))
        self.assertEqual([t.kind for t in card.tags], ["first", "retry"])


class OpenAndBurst(unittest.TestCase):
    def test_burst_lands_in_one_card_after_the_quiet_window(self):
        sim = Sim(T0 + 60 * MIN)
        newest = sim.clock - 21 * MIN
        prs = [pr(n, newest - (4 - i) * 2 * MIN) for i, n in enumerate([1460, 1461, 1462, 1463])]
        plans = sim.plan(gh_of(prs))
        self.assertEqual(types(plans), ["open_card"])
        action = plans[0]["actions"][0]
        self.assertEqual(action["prs"], [1460, 1461, 1462, 1463])
        self.assertEqual(action["text"], sweep.first_message(CFG, [1460, 1461, 1462, 1463]))
        done = sim.sweep(gh_of(prs))
        self.assertEqual(sum(1 for k, _ in done if k == "open_card"), 1)
        tags = [a for k, a in done if k == "tag"]
        self.assertEqual(len(tags), 1)
        self.assertEqual((tags[0]["kind"], tags[0]["prs"]), ("first", [1460, 1461, 1462, 1463]))
        self.assertIn("(MAP-1)", tags[0]["text"])

    def test_inside_the_quiet_window_nothing_opens(self):
        sim = Sim(T0 + 60 * MIN)
        self.assertEqual(sim.plan(gh_of([pr(1, sim.clock - 5 * MIN)])), [])

    def test_zero_window_opens_a_just_created_pr(self):
        # one second after the sweep's clock: the pull request opened while the open list was being read
        for created in (0, 1):
            sim = Sim(T0 + 60 * MIN)
            plans = sweep.plan(gh_of([pr(1, sim.clock + created)]), sim.thread_list(), sim.clock, dict(CFG, quiet_minutes=0))
            self.assertEqual(types(plans), ["open_card"], created)

    def test_high_priority_is_ready_at_once_and_alone(self):
        sim = Sim(T0 + 60 * MIN)
        prs = [pr(1, sim.clock - 3 * MIN, "high"), pr(2, sim.clock - 2 * MIN, "low")]
        plans = sim.plan(gh_of(prs))
        self.assertEqual(plans[0]["actions"][0]["prs"], [1])
        self.assertEqual(plans[0]["actions"][0]["priority"], "high")
        self.assertIn("<@" + SEV + "> PRs do Dependabot", plans[0]["actions"][0]["text"])

    def test_three_hour_cap_makes_everything_ready(self):
        sim = Sim(T0 + 600 * MIN)
        prs = [pr(1, sim.clock - 181 * MIN), pr(2, sim.clock - 1 * MIN)]
        self.assertEqual(sim.plan(gh_of(prs))[0]["actions"][0]["prs"], [1, 2])
        prs = [pr(1, sim.clock - 170 * MIN), pr(2, sim.clock - 1 * MIN)]
        self.assertEqual(sim.plan(gh_of(prs)), [])

    def test_the_card_takes_the_highest_priority_of_the_ready_prs(self):
        sim = Sim(T0 + 600 * MIN)
        prs = [pr(1, sim.clock - 60 * MIN, "low"), pr(2, sim.clock - 59 * MIN, "high")]
        self.assertEqual(sim.plan(gh_of(prs))[0]["actions"][0]["priority"], "high")

    def test_no_prs_no_actions(self):
        self.assertEqual(Sim().plan(gh_of()), [])

    def test_batch_max_and_order_over_two_sweeps(self):
        sim = Sim(T0 + 600 * MIN)
        base = sim.clock - 100 * MIN
        prs = [pr(n, base + n, "high" if n == 7 else "medium") for n in range(1, 8)]
        done = sim.sweep(gh_of(prs))
        tag = [a for k, a in done if k == "tag"][0]
        self.assertEqual(tag["kind"], "first")
        self.assertEqual(tag["prs"], [7, 1, 2, 3, 4])  # high first, then oldest, five at most
        # The batch is open (no progress yet): the rest waits.
        sim.clock += 10 * MIN
        self.assertEqual(types(sim.plan(gh_of(prs)), "new"), [])


class Idempotence(unittest.TestCase):
    def test_second_run_posts_nothing(self):
        sim = Sim(T0 + 600 * MIN)
        prs = [pr(1, sim.clock - 100 * MIN), pr(2, sim.clock - 99 * MIN)]
        sim.sweep(gh_of(prs))
        sim.clock += 5
        self.assertEqual(sim.plan(gh_of(prs)), [])
        self.assertEqual(sim.sweep(gh_of(prs)), [])

    def test_lines_are_not_repeated(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([1, 2])
        sim.tag(root, [1, 2])
        sim.clock += HOUR
        known = {2: merged(sim.clock - 30 * MIN)}
        first = sim.sweep(gh_of([pr(1, T0)], known))
        self.assertEqual([k for k, _ in first], ["update"])
        self.assertEqual(sim.sweep(gh_of([pr(1, T0)], known)), [])

    def test_a_card_resumes_without_a_second_card(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.root(sweep.first_message(CFG, [1]))
        plans = sim.plan(gh_of([pr(1, sim.clock - 90 * MIN)]))
        self.assertEqual(plans, [])  # the root is the target: no second card opens


class CrashAfterFirstMessage(unittest.TestCase):
    def setUp(self):
        self.sim = Sim(T0 + 600 * MIN)
        self.root = self.sim.root(sweep.first_message(CFG, [1, 2]))
        self.gh = gh_of([pr(1, T0, "low"), pr(2, T0, "high")])

    def after(self, minutes=30):
        self.sim.clock += minutes * MIN

    def test_nothing_yet_waits_then_alerts_once(self):
        self.assertEqual(self.sim.plan(self.gh), [])
        self.after(180)
        plans = self.sim.plan(self.gh)
        self.assertEqual([a["type"] for a in plans[0]["actions"]], ["alert"])
        self.assertEqual(plans[0]["actions"][0]["key"], "create")
        self.sim.reply(self.root, HOB, plans[0]["actions"][0]["text"])
        self.assertEqual(self.sim.plan(self.gh), [])

    def test_priority_answer_when_severino_asked(self):
        self.sim.sev(self.root, f"<@{HOB}> qual a prioridade desta tarefa?")
        self.after()
        plans = self.sim.plan(self.gh)
        act = plans[0]["actions"]
        self.assertEqual([a["type"] for a in act], ["priority_answer"])
        self.assertEqual(act[0]["text"], f"<@{SEV}> high")  # the highest of the card's PRs
        self.sim.hob(self.root, act[0]["text"])
        self.assertEqual(self.sim.plan(self.gh), [])  # answered, waiting for Severino

    def test_convert_to_task_only_after_nenhuma_tarefa_pendente(self):
        self.sim.sev(self.root, f"<@{HOB}> qual a prioridade desta tarefa?")
        self.sim.hob(self.root, f"<@{SEV}> high")
        self.after(5)
        self.assertEqual(self.sim.plan(self.gh), [])
        self.sim.sev(self.root, "Nenhuma tarefa pendente encontrada para definir prioridade. :error-win:")
        self.after()
        act = self.sim.plan(self.gh)[0]["actions"]
        self.assertEqual([(a["type"], a["text"]) for a in act], [("convert", f"<@{SEV}> convert to task high")])
        self.sim.hob(self.root, act[0]["text"])
        self.after(5)
        self.assertEqual(self.sim.plan(self.gh), [])

    def test_already_has_a_task_counts_as_confirmed(self):
        self.sim.sev(self.root, f"<@{HOB}> qual a prioridade desta tarefa?")
        self.sim.hob(self.root, f"<@{SEV}> high")
        self.sim.sev(self.root, "Nenhuma tarefa pendente encontrada para definir prioridade. :error-win:")
        self.sim.hob(self.root, f"<@{SEV}> convert to task high")
        self.sim.sev(self.root, "Esta thread já tem uma tarefa: <https://map.example/t/7|MAP-77>")
        self.after()
        card = sweep.parse_thread(CFG, self.sim.thread_list()[0])
        self.assertTrue(card.confirmed)
        self.assertEqual(card.key, "MAP-77")
        act = self.sim.plan(self.gh)[0]["actions"]
        self.assertEqual([a["type"] for a in act], ["label"])
        self.assertEqual(act[0]["text"], f"<@{SEV}> label security")

    def test_already_has_a_task_without_a_link_counts_too(self):
        self.sim.sev(self.root, "Esta thread já tem uma tarefa: MAP-78")
        card = sweep.parse_thread(CFG, self.sim.thread_list()[0])
        self.assertTrue(card.confirmed)
        self.assertEqual(card.key, "MAP-78")

    def test_already_has_a_task_with_a_bare_map_id_counts_too(self):
        # Severino's fallback for the Lerian Map backend when it cannot read the task: the bare numeric id.
        self.sim.sev(self.root, "Esta thread já tem uma tarefa: 42")
        card = sweep.parse_thread(CFG, self.sim.thread_list()[0])
        self.assertTrue(card.confirmed)
        self.assertEqual(card.key, "MAP-42")  # Map's display key, as Severino's own scrape names it
        self.assertEqual(sweep.sev_confirmation("Esta thread já tem uma tarefa: `42`"), ("MAP-42", ""))

    def test_waiting_for_a_priority_does_not_confirm(self):
        self.sim.sev(self.root, "Esta thread já tem uma tarefa aguardando prioridade. Responda com `@severino low`")
        self.assertFalse(sweep.parse_thread(CFG, self.sim.thread_list()[0]).confirmed)

    def test_label_then_the_first_tag(self):
        self.sim.sev(self.root, "Tarefa criada ✅\n• <https://map.example/t/7|MAP-7>")
        self.after()
        self.assertEqual(types(self.sim.plan(self.gh)), ["label"])
        self.sim.hob(self.root, f"<@{SEV}> label security")
        self.sim.sev(self.root, "<https://map.example/t/7|MAP-7> classificada como `security`.")
        self.after()
        act = self.sim.plan(self.gh)[0]["actions"]
        self.assertEqual([a["type"] for a in act], ["tag"])
        self.assertEqual((act[0]["kind"], act[0]["prs"]), ("first", [2, 1]))
        self.assertIn("(MAP-7)", act[0]["text"])

    def test_three_failed_attempts_then_one_alert(self):
        self.sim.sev(self.root, f"<@{HOB}> qual a prioridade desta tarefa?")
        for _ in range(3):
            self.sim.hob(self.root, f"<@{SEV}> medium")
            self.sim.sev(self.root, "Nenhuma tarefa pendente encontrada para definir prioridade. :error-win:")
        self.after()
        act = self.sim.plan(self.gh)[0]["actions"]
        self.assertEqual([(a["type"], a["key"]) for a in act], [("alert", "create")])
        self.sim.hob(self.root, act[0]["text"])
        self.after()
        self.assertEqual(self.sim.plan(self.gh), [])

    def test_a_step_is_not_repeated_within_ten_minutes(self):
        self.sim.sev(self.root, f"<@{HOB}> qual a prioridade desta tarefa?")
        self.sim.hob(self.root, f"<@{SEV}> medium")
        self.sim.sev(self.root, "Nenhuma tarefa pendente encontrada para definir prioridade. :error-win:")
        self.sim.hob(self.root, f"<@{SEV}> convert to task medium")
        self.sim.sev(self.root, "Nenhuma tarefa pendente encontrada para definir prioridade. :error-win:")
        self.assertEqual(self.sim.plan(self.gh), [])
        self.after(11)
        self.assertEqual(types(self.sim.plan(self.gh)), ["convert"])


class UpdatesAndEnd(unittest.TestCase):
    def card(self, numbers, tagged=True):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card(numbers)
        if tagged:
            sim.tag(root, numbers)
        return sim, root

    def test_closes_merges_in_order_in_one_message(self):
        sim, root = self.card([1, 2, 3, 4])
        sim.clock += HOUR
        gh = gh_of(
            [pr(4, T0)],
            {
                1: closed(sim.clock - 5 * MIN, superseded_by=9, by_dependabot=True),
                2: merged(sim.clock - 5 * MIN),
                3: closed(sim.clock - 5 * MIN),
            },
        )
        gh["open"].append(pr(9, sim.clock - 1 * MIN))
        plans = sim.plan(gh)
        update = actions(plans, "update")[0]
        self.assertEqual(
            update["lines"][:3],
            [
                f"{link(1)} fechado sem merge: o Dependabot o substituiu pelo {link(9)}.",
                f"{link(3)} fechado sem merge.",
                f"{link(2)} mergeado.",
            ],
        )

    def test_by_dependabot_and_plain_close_lines(self):
        self.assertEqual(sweep.line_closed(CFG, 124, None, True), f"{link(124)} fechado sem merge pelo Dependabot.")
        self.assertEqual(sweep.line_closed(CFG, 126), f"{link(126)} fechado sem merge.")
        self.assertEqual(sweep.line_reopened(CFG, 127), f"{link(127)} reaberto.")
        self.assertEqual(sweep.line_joined(CFG, 150, "low"), f"{link(150)} entrou neste card · prioridade baixa")
        self.assertEqual(sweep.line_joined(CFG, 150, "medium"), f"{link(150)} entrou neste card · prioridade média")
        self.assertEqual(
            sweep.line_joined(CFG, 150, "high"),
            f"{link(150)} entrou neste card · prioridade alta (atualização de segurança)",
        )

    def test_line_order_closes_merges_reopens_joins(self):
        sim, root = self.card([1, 2, 3])
        sim.hob(root, sweep.line_closed(CFG, 3))
        sim.clock += HOUR
        gh = gh_of(
            [pr(3, T0), pr(8, sim.clock - 90 * MIN)],
            {1: closed(sim.clock - 1 * MIN), 2: merged(sim.clock - 1 * MIN)},
        )
        update = actions(sim.plan(gh), "update")[0]
        self.assertEqual(
            update["lines"],
            [
                f"{link(1)} fechado sem merge.",
                f"{link(2)} mergeado.",
                f"{link(3)} reaberto.",
                sweep.line_joined(CFG, 8, "medium"),
            ],
        )
        self.assertEqual(update["prs"], [1, 2, 3, 8])

    def test_mixed_merged_and_closed_end_in_done(self):
        sim, root = self.card([1, 2])
        sim.clock += HOUR
        gh = gh_of([], {1: closed(sim.clock - 30 * MIN), 2: merged(sim.clock - 30 * MIN)})
        plans = sim.plan(gh)
        update, end = actions(plans, "update")[0], actions(plans, "end")[0]
        self.assertEqual(update["end_line"], sweep.END_DONE)
        self.assertEqual((end["command"], end["text"]), ("done", f"<@{SEV}> done"))
        self.assertEqual(sweep.compose_update(update).split("\n")[-1], sweep.END_DONE)
        self.assertNotIn(sweep.END_DONE, sweep.compose_update(update, include_end=False))
        self.assertEqual(
            sweep.compose_update(update),
            f"{link(1)} fechado sem merge.\n{link(2)} mergeado.\n{sweep.END_DONE}",
        )

    def test_all_closed_end_in_delete(self):
        sim, root = self.card([1, 2])
        sim.clock += HOUR
        gh = gh_of([], {1: closed(sim.clock - 30 * MIN), 2: closed(sim.clock - 30 * MIN, by_dependabot=True)})
        plans = sim.plan(gh)
        self.assertEqual(actions(plans, "update")[0]["end_line"], sweep.END_DELETE)
        self.assertEqual(actions(plans, "end")[0]["command"], "delete")
        self.assertTrue(sweep.is_severino_safe(sweep.END_DELETE) and sweep.is_severino_safe(sweep.END_DONE))

    def test_inside_the_quiet_window_the_card_does_not_end(self):
        sim, root = self.card([1])
        sim.clock += HOUR
        gh = gh_of([], {1: merged(sim.clock - 5 * MIN)})
        self.assertEqual(types(sim.plan(gh)), ["update"])  # the line, but no end
        sim.hob(root, sweep.line_merged(CFG, 1))
        self.assertEqual(sim.plan(gh), [])
        sim.clock += 20 * MIN
        plans = sim.plan(gh)
        self.assertEqual(types(plans), ["update", "end"])  # the end line, which only the end may post
        self.assertEqual(actions(plans, "update")[0]["lines"], [])
        self.assertEqual(actions(plans, "update")[0]["end_line"], sweep.END_DONE)

    def test_without_a_quiet_window_the_card_ends_with_the_merge_line(self):
        sim, root = self.card([1])
        sim.clock += HOUR
        gh = gh_of([], {1: merged(sim.clock - 10)})
        self.assertEqual(types(sim.plan(gh)), ["update"])  # the default window still waits
        plans = sweep.plan(gh, sim.thread_list(), sim.clock, dict(CFG, quiet_minutes=0))
        self.assertEqual(types(plans), ["update", "end"])
        self.assertEqual(actions(plans, "update")[0]["lines"], [sweep.line_merged(CFG, 1)])
        self.assertEqual(actions(plans, "update")[0]["end_line"], sweep.END_DONE)

    def test_without_a_quiet_window_a_close_during_the_read_still_ends_the_card(self):
        sim, root = self.card([1])
        sim.clock += HOUR
        gh = gh_of([], {1: merged(sim.clock + 1)})
        plans = sweep.plan(gh, sim.thread_list(), sim.clock, dict(CFG, quiet_minutes=0))
        self.assertEqual(types(plans), ["update", "end"])

    def test_without_a_quiet_window_an_open_member_keeps_the_card(self):
        sim, root = self.card([1, 2])
        sim.clock += HOUR
        gh = gh_of([pr(2, sim.clock - 3 * HOUR)], {1: merged(sim.clock - 10)})
        plans = sweep.plan(gh, sim.thread_list(), sim.clock, dict(CFG, quiet_minutes=0))
        self.assertNotIn("end", types(plans))

    def test_supersede_inside_the_quiet_window_does_not_end_the_card(self):
        sim, root = self.card([123])
        sim.clock += HOUR
        gh = gh_of(
            [pr(150, sim.clock - 2 * MIN)],  # the replacement: open, unplaced, younger than the quiet window
            {123: closed(sim.clock - 3 * MIN, superseded_by=150, by_dependabot=True)},
        )
        self.assertNotIn("end", types(sim.plan(gh)))
        # Even once the close is old, an open replacing PR blocks the end (whether it joined or not).
        sim.clock += 30 * MIN
        gh = gh_of([pr(150, sim.clock - 32 * MIN)], {123: closed(sim.clock - 33 * MIN, superseded_by=150)})
        plans = sim.plan(gh)
        self.assertNotIn("end", types(plans))
        self.assertTrue(any("entrou neste card" in line for a in actions(plans, "update") for line in a["lines"]))

    def test_an_unplaced_open_pr_blocks_the_target_end(self):
        sim, root = self.card([1])
        sim.clock += HOUR
        gh = gh_of([pr(5, sim.clock - 1 * MIN)], {1: closed(sim.clock - 40 * MIN)})
        self.assertNotIn("end", types(sim.plan(gh)))

    def test_unknown_member_state_blocks_the_end(self):
        sim, root = self.card([1, 2])
        sim.clock += HOUR
        gh = gh_of([], {1: closed(sim.clock - 40 * MIN)})  # nothing known about #2
        self.assertNotIn("end", types(sim.plan(gh)))
        self.assertEqual(sweep.members_to_lookup(CFG, sim.thread_list(), []), [1, 2])
        self.assertEqual(sweep.members_to_lookup(CFG, sim.thread_list(), [2]), [1])

    def test_pre_end_reread(self):
        sim, root = self.card([1])
        sim.clock += HOUR
        end = actions(sim.plan(gh_of([], {1: merged(sim.clock - 40 * MIN)})), "end")[0]
        self.assertTrue(end["check_unplaced"])
        self.assertTrue(sweep.end_still_valid(end, []))
        self.assertFalse(sweep.end_still_valid(end, [77]))  # a new Dependabot PR appeared since the first read
        self.assertFalse(sweep.end_still_valid(end, [1]))  # a member was reopened
        self.assertTrue(sweep.end_still_valid(end, [77], check_unplaced=False))
        done = sim.sweep(gh_of([], {1: merged(sim.clock - 40 * MIN)}))  # no #77 open: the line and the end
        self.assertEqual([k for k, _ in done], ["update", "end"])
        # The sim honours it: with #77 open the update goes out without the end line and no command is sent.
        sim2, root2 = self.card([1])
        sim2.clock += HOUR
        plan_gh = gh_of([], {1: merged(sim2.clock - 40 * MIN)})
        reread = gh_of([pr(77, sim2.clock)], plan_gh["known"])
        entry = sim2.plan(plan_gh)[0]
        posted = []
        for action in entry["actions"]:
            if action["type"] == "update":
                end = next(a for a in entry["actions"] if a["type"] == "end")
                posted.append(sweep.compose_update(action, sweep.end_still_valid(end, [p["number"] for p in reread["open"]])))
        self.assertEqual(posted, [f"{link(1)} mergeado."])

    def test_end_command_retries_then_alerts(self):
        sim, root = self.card([1])
        sim.sev_end = "refuse"
        sim.clock += HOUR
        gh = gh_of([], {1: closed(sim.clock - 40 * MIN)})
        first = sim.sweep(gh)
        self.assertEqual([k for k, _ in first], ["update", "end"])
        self.assertEqual(first[1][1]["attempt"], 1)
        for attempt in (2, 3):
            sim.clock += HOUR
            again = sim.sweep(gh)
            self.assertEqual([k for k, _ in again], ["end"])  # the end line is recorded: only the command repeats
            self.assertEqual(again[0][1]["attempt"], attempt)
        sim.clock += HOUR
        last = sim.sweep(gh)
        self.assertEqual([(k, a["key"]) for k, a in last], [("alert", "delete")])
        sim.clock += HOUR
        self.assertEqual(sim.sweep(gh), [])

    def test_done_alert_wording(self):
        text = sweep.alert_command_text(CFG, "done")
        self.assertEqual(
            text,
            f"<!subteam^{ALERT}> o Severino não confirmou o done deste card em três tentativas. Uma pessoa precisa encerrá-lo.",
        )

    def test_reaction_failure_with_deletado_reply_is_terminal(self):
        sim, root = self.card([1])
        sim.sev_end = "reaction_fail"
        sim.clock += HOUR
        gh = gh_of([], {1: closed(sim.clock - 40 * MIN)})
        sim.sweep(gh)
        card = sweep.parse_thread(CFG, sim.thread_list()[0])
        self.assertTrue(card.terminal)
        sim.clock += HOUR
        self.assertEqual(sim.sweep(gh), [])

    def test_reopen_is_a_line_and_not_a_new_hand_off(self):
        sim, root = self.card([1, 2])
        sim.reply(root, REV, f"Resultado: A\n<{url(2)}|example#2> @ abc1234")
        sim.hob(root, sweep.line_closed(CFG, 2))
        sim.clock += 3 * HOUR
        sim.reply(root, REV, f"Resultado: A\n<{url(1)}|example#1> @ abc1234")
        gh = gh_of([pr(1, T0), pr(2, T0)])
        plans = sim.plan(gh)
        self.assertEqual(types(plans), ["update"])
        self.assertEqual(actions(plans, "update")[0]["lines"], [f"{link(2)} reaberto."])
        sim.hob(root, f"{link(2)} reaberto.")
        # #2 was analysed before it closed: reopening it does not send it to the reviewer again.
        self.assertEqual(types(sim.plan(gh)), [])

    def test_reopened_never_tagged_pr_is_still_pending(self):
        sim, root = self.card([1, 2], tagged=False)
        sim.hob(root, sweep.line_closed(CFG, 2))
        sim.clock += HOUR
        gh = gh_of([pr(1, T0), pr(2, T0)])
        plans = sim.plan(gh)
        self.assertEqual(types(plans), ["update", "tag"])
        self.assertEqual(actions(plans, "tag")[0]["prs"], [1, 2])


class Gate(unittest.TestCase):
    def setUp(self):
        self.sim = Sim(T0 + 600 * MIN)
        self.root = self.sim.new_card([1, 2])
        self.sim.tag(self.root, [1, 2])
        self.gh = gh_of([pr(1, T0), pr(2, T0), pr(3, self.sim.clock - 100 * MIN)])

    def test_batch_open_blocks_a_later_tag_then_to_review_releases_it(self):
        self.sim.clock += 10 * MIN
        plans = self.sim.plan(self.gh)
        self.assertEqual(types(plans), ["update"])  # #3 joins, but the card is not tagged
        self.sim.hob(self.root, sweep.line_joined(CFG, 3, "medium"))
        self.sim.clock += 5 * MIN
        self.assertEqual(self.sim.plan(self.gh), [])
        # No Resultado from the reviewer: only the move to TO REVIEW can release the gate.
        self.sim.clock += 5 * MIN
        self.assertEqual(self.sim.plan(self.gh), [])
        self.sim.sev(self.root, "O card <https://map.example/t/7|MAP-7> foi movido para *TO REVIEW* :review:")
        self.sim.clock += 5 * MIN
        act = actions(self.sim.plan(self.gh), "tag")
        self.assertEqual([(a["kind"], a["prs"]) for a in act], [("later", [3])])
        self.assertIn("neste card", act[0]["text"])
        self.assertIn("O card já tem dono", act[0]["text"])

    def test_busy_in_progress_blocks_and_stale_in_progress_does_not(self):
        self.sim.hob(self.root, sweep.line_joined(CFG, 3, "medium"))
        for n in (1, 2):
            self.sim.reply(self.root, REV, f"Resultado: A\n<{url(n)}|example#{n}> @ abc1234")
        self.sim.sev(self.root, "O card <https://map.example/t/7|MAP-7> foi movido para *IN PROGRESS* :hourglass-2:")
        self.sim.clock += 3 * HOUR
        self.assertEqual(types(self.sim.plan(self.gh)), [])  # tagged 3 h ago, IN PROGRESS 3 h ago: busy
        self.sim.clock += 6 * HOUR
        self.assertEqual(types(self.sim.plan(self.gh)), ["tag"])  # more than 8 h: not busy

    def test_paused_blocks(self):
        for n in (1, 2):
            self.sim.reply(self.root, REV, f"Resultado: A\n<{url(n)}|example#{n}> @ abc1234")
        self.sim.sev(self.root, "O card <https://map.example/t/7|MAP-7> foi movido para *BLOCKED* :blocked:")
        self.sim.clock += 3 * HOUR
        self.assertNotIn("tag", types(self.sim.plan(self.gh)))

    def test_batch_with_progress_does_not_hold_the_gate(self):
        for n in (1, 2):
            self.sim.reply(self.root, REV, f"Resultado: A\n<{url(n)}|example#{n}> @ abc1234")
        self.sim.hob(self.root, sweep.line_joined(CFG, 3, "medium"))
        self.sim.clock += 10 * MIN
        self.assertEqual(types(self.sim.plan(self.gh)), ["tag"])

    def test_without_a_reviewer_the_gate_is_time_based(self):
        cfg = dict(CFG, reviewer="")
        self.sim.hob(self.root, sweep.line_joined(CFG, 3, "medium"))
        self.sim.clock += 10 * MIN
        self.assertEqual(sweep.plan(self.gh, self.sim.thread_list(), self.sim.clock, cfg), [])
        self.sim.clock += 2 * HOUR
        plans = sweep.plan(self.gh, self.sim.thread_list(), self.sim.clock, cfg)
        # Retries are off without a reviewer: only the pending PR #3 is tagged.
        self.assertEqual([(a["kind"], a["prs"]) for a in actions(plans, "tag")], [("later", [3])])
        self.assertEqual(actions(plans, "alert"), [])


class Watchdog(unittest.TestCase):
    def test_retry_then_alert_and_pr_mudou_is_not_progress(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([1, 2])
        sim.tag(root, [1, 2])
        gh = gh_of([pr(1, T0), pr(2, T0)])
        sim.clock += 90 * MIN
        self.assertEqual(sim.plan(gh), [])  # inside busy_hours
        sim.reply(root, REV, f"O <{url(2)}|example#2> mudou durante a análise; não deixei review.")
        sim.reply(root, REV, f"Resultado: A\n<{url(1)}|example#1> @ abc1234")
        sim.clock += 40 * MIN
        plans = sim.plan(gh)
        tag = actions(plans, "tag")
        self.assertEqual([(a["kind"], a["prs"]) for a in tag], [("retry", [2])])
        self.assertIn("nova tentativa", tag[0]["text"])
        sim.hob(root, tag[0]["text"])
        sim.clock += 10 * MIN
        self.assertEqual(sim.plan(gh), [])  # the retry batch is open
        sim.clock += 2 * HOUR
        plans = sim.plan(gh)
        self.assertEqual(types(plans), ["alert"])
        alert = plans[0]["actions"][0]
        self.assertEqual((alert["key"], alert["prs"]), ("watchdog", [2]))
        self.assertEqual(
            alert["text"],
            f"<!subteam^{ALERT}> estes PRs do Dependabot seguem sem análise automática depois de uma nova "
            f"tentativa: {link(2)}. Uma pessoa do time precisa revisá-los.",
        )
        sim.hob(root, alert["text"])
        sim.clock += 5 * HOUR
        self.assertEqual(sim.plan(gh), [])  # once

    def test_alerted_pr_stops_holding_the_gate(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([1, 2])
        sim.tag(root, [1])
        sim.clock += 3 * HOUR
        sim.tag(root, [1], "retry")
        sim.hob(root, sweep.alert_watchdog_text(CFG, [1]))
        sim.hob(root, sweep.line_joined(CFG, 2, "medium"))
        sim.clock += 10 * MIN
        gh = gh_of([pr(1, T0), pr(2, T0)])
        plans = sim.plan(gh)
        self.assertEqual([(a["kind"], a["prs"]) for a in actions(plans, "tag")], [("later", [2])])

    def test_retry_text_exact(self):
        text = sweep.tag_text(CFG, "retry", [150], "MAP-14200")
        self.assertEqual(
            text,
            f"<@{AGENT}> nova tentativa: estes PRs do Dependabot de `{REPO}` ainda não têm análise: {url(150)} "
            "(MAP-14200). Passe-os de novo ao dono do card.",
        )
        self.assertEqual(
            sweep.tag_text(CFG, "first", [139, 140], "MAP-14200"),
            f"<@{AGENT}> faça a triagem destes PRs do Dependabot de `{REPO}` e passe ao agente do domínio: "
            f"{url(139)}, {url(140)} (MAP-14200)",
        )
        self.assertEqual(
            sweep.tag_text(CFG, "later", [150], "MAP-14200"),
            f"<@{AGENT}> novos PRs do Dependabot de `{REPO}` neste card: {url(150)} (MAP-14200). "
            "O card já tem dono: passe só estes PRs a ele.",
        )


class Readopt(unittest.TestCase):
    def test_a_card_ended_by_a_person_leaves_its_open_pr_tracked_only(self):
        sim = Sim(T0 + 600 * MIN)
        old = sim.new_card([128, 129])
        sim.tag(old, [128, 129])
        sim.hob(old, sweep.line_merged(CFG, 129))
        sim.react(old, "done-2")  # a person closed the card with #128 still open
        sim.clock += 3 * HOUR
        gh = gh_of([pr(128, T0), pr(200, sim.clock - 90 * MIN)])
        plans = sim.plan(gh)
        self.assertEqual(types(plans), ["open_card"])
        self.assertEqual(plans[0]["actions"][0]["prs"], [128, 200])
        done = sim.sweep(gh)
        update = [a for k, a in done if k == "update"][0]
        self.assertEqual(
            update["lines"],
            [
                f"{link(128)} entrou neste card · o card anterior foi encerrado com este PR aberto; ele não volta para a análise automática."
            ],
        )
        tag = [a for k, a in done if k == "tag"][0]
        self.assertEqual(tag["prs"], [200])  # #128 is never tagged
        sim.clock += 10 * MIN
        self.assertEqual(sim.sweep(gh), [])
        card = sweep.parse_thread(CFG, [t for t in sim.thread_list() if t["root"]["ts"] != old][0])
        self.assertTrue(card.members[128].tracked_only)

    def test_tracked_only_member_is_never_retagged_nor_retried(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([5, 6])
        sim.tag(root, [6])
        sim.hob(root, sweep.line_joined(CFG, 5, "medium", tracked_only=True))
        sim.clock += 10 * HOUR
        gh = gh_of([pr(5, T0), pr(6, T0)])
        plans = sim.plan(gh)
        retries = [a for a in actions(plans, "tag")]
        self.assertEqual([(a["kind"], a["prs"]) for a in retries], [("retry", [6])])
        sim.hob(root, retries[0]["text"])
        sim.clock += 10 * HOUR
        plans = sim.plan(gh)
        self.assertEqual([(a["key"], a["prs"]) for a in actions(plans, "alert")], [("watchdog", [6])])
        self.assertEqual(actions(plans, "tag"), [])

    def test_tracked_only_pr_still_gets_lines_and_blocks_the_end_until_closed(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([5])
        sim.hob(root, sweep.line_joined(CFG, 5, "medium", tracked_only=True))
        sim.clock += HOUR
        self.assertEqual(sim.plan(gh_of([pr(5, T0)])), [])
        plans = sim.plan(gh_of([], {5: merged(sim.clock - 30 * MIN)}))
        self.assertEqual(types(plans), ["update", "end"])

    def test_a_card_ended_by_the_sweep_does_not_readopt(self):
        sim = Sim(T0 + 600 * MIN)
        old = sim.new_card([1])
        sim.hob(old, f"{sweep.line_closed(CFG, 1)}\n{sweep.END_DELETE}")
        sim.hob(old, f"<@{SEV}> delete")
        sim.react(old, "deleted")
        sim.clock += HOUR
        gh = gh_of([pr(1, sim.clock - 90 * MIN)])  # reopened after the end
        plans = sim.plan(gh)
        self.assertEqual(types(plans), ["open_card"])
        done = sim.sweep(gh)
        self.assertEqual([a["prs"] for k, a in done if k == "tag"], [[1]])  # a normal member again


class LegacyCards(unittest.TestCase):
    def test_closed_unmerged_gives_a_line_then_delete(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.legacy_card(13821)
        sim.clock += HOUR
        gh = gh_of([], {13821: closed(sim.clock - 30 * MIN, by_dependabot=True)})
        plans = sim.plan(gh)
        self.assertEqual(types(plans), ["update", "end"])
        self.assertEqual(plans[0]["kind"], "legacy")
        self.assertEqual(actions(plans, "update")[0]["lines"], [f"{link(13821)} fechado sem merge pelo Dependabot."])
        self.assertEqual(actions(plans, "end")[0]["command"], "delete")
        self.assertFalse(actions(plans, "end")[0]["check_unplaced"])

    def test_merged_gives_done(self):
        sim = Sim(T0 + 600 * MIN)
        sim.legacy_card(5)
        sim.clock += HOUR
        plans = sim.plan(gh_of([], {5: merged(sim.clock - 30 * MIN)}))
        self.assertEqual(actions(plans, "end")[0]["command"], "done")

    def test_legacy_cards_never_get_tags_joins_or_new_members(self):
        sim = Sim(T0 + 600 * MIN)
        sim.legacy_card(5)
        sim.clock += HOUR
        gh = gh_of([pr(5, T0), pr(6, sim.clock - 90 * MIN)])
        plans = sim.plan(gh)
        self.assertEqual(types(plans), ["open_card"])  # #6 opens its own repository card; the legacy card is left alone
        self.assertEqual(plans[0]["actions"][0]["prs"], [6])

    def test_legacy_open_pr_is_placed_so_it_is_not_carded_again(self):
        sim = Sim(T0 + 600 * MIN)
        sim.legacy_card(5)
        sim.clock += HOUR
        self.assertEqual(sim.plan(gh_of([pr(5, T0)])), [])

    def test_legacy_end_waits_for_the_quiet_window_but_not_for_the_replacement(self):
        sim = Sim(T0 + 600 * MIN)
        sim.legacy_card(5)
        sim.clock += HOUR
        # The replacement #6 joins the repository card, never this one: it does not hold the legacy end.
        gh = gh_of([pr(6, sim.clock - 1 * MIN)], {5: closed(sim.clock - 30 * MIN, superseded_by=6)})
        self.assertEqual(types(sim.plan(gh), "legacy"), ["update", "end"])
        gh = gh_of([pr(6, sim.clock - 1 * MIN)], {5: closed(sim.clock - 5 * MIN, superseded_by=6)})
        self.assertNotIn("end", types(sim.plan(gh)))  # still inside the quiet window

    def test_legacy_card_ended_by_a_person_with_the_pr_open_is_tracked_only(self):
        sim = Sim(T0 + 600 * MIN)
        old = sim.legacy_card(5)
        sim.react(old, "done-2")
        sim.clock += HOUR
        gh = gh_of([pr(5, T0), pr(6, sim.clock - 90 * MIN)])
        done = sim.sweep(gh)
        self.assertEqual([a["prs"] for k, a in done if k == "tag"], [[6]])


class Texts(unittest.TestCase):
    def test_first_message_exact(self):
        self.assertEqual(
            sweep.first_message(CFG, [139, 140]),
            f"<@{SEV}> PRs do Dependabot em `{REPO}`: {link(139)}, {link(140)}\n"
            "Card do repositório: os PRs que o Dependabot abrir depois entram nesta thread, e o Hob-bot avisa aqui "
            "quando um deles é mergeado ou fechado sem merge.",
        )

    def test_commands_go_alone(self):
        self.assertEqual(sweep.cmd_priority(CFG, "high"), f"<@{SEV}> high")
        self.assertEqual(sweep.cmd_convert(CFG, "low"), f"<@{SEV}> convert to task low")
        self.assertEqual(sweep.cmd_label(CFG), f"<@{SEV}> label security")
        self.assertEqual(sweep.cmd_end(CFG, "done"), f"<@{SEV}> done")
        self.assertEqual(sweep.cmd_end(CFG, "delete"), f"<@{SEV}> delete")

    def test_every_text_is_severino_safe(self):
        notes = [
            sweep.line_closed(CFG, 1, 2),
            sweep.line_closed(CFG, 1, None, True),
            sweep.line_closed(CFG, 1),
            sweep.line_merged(CFG, 1),
            sweep.line_reopened(CFG, 1),
            sweep.line_joined(CFG, 1, "low"),
            sweep.line_joined(CFG, 1, "high"),
            sweep.line_joined(CFG, 1, "medium", tracked_only=True),
            sweep.END_DONE,
            sweep.END_DELETE,
        ]
        for text in notes:
            with self.subTest(text[:40]):
                self.assertTrue(sweep.is_severino_safe(text), text)  # no mention at all
        tags = [sweep.tag_text(CFG, k, [1, 2], "MAP-1") for k in ("first", "later", "retry")]
        for text in tags:
            self.assertTrue(sweep.is_severino_safe(text, {f"<@{AGENT}>"}), text)
            self.assertNotIn(f"<@{SEV}>", text)
        alerts = [sweep.alert_watchdog_text(CFG, [1, 2])] + [sweep.alert_command_text(CFG, k) for k in (*sweep.ALERT_WHAT, "label")]
        alerts += [sweep.alert_command_text(CFG, "create", silent) for silent in (False, True)]
        for text in alerts:
            self.assertTrue(sweep.is_severino_safe(text, {f"<!subteam^{ALERT}>"}), text)
            self.assertNotIn(f"<@{SEV}>", text)
        commands = [
            sweep.cmd_priority(CFG, "low"),
            sweep.cmd_convert(CFG, "low"),
            sweep.cmd_label(CFG),
            sweep.cmd_end(CFG, "done"),
            sweep.cmd_end(CFG, "delete"),
        ]
        for text in commands:
            self.assertTrue(sweep.is_severino_safe(text, {f"<@{SEV}>"}), text)
            self.assertEqual(text.count("<@"), 1)

    def test_every_planned_text_is_safe(self):
        """Run a whole lifecycle and check each Hob-bot message in the thread."""
        sim = Sim(T0 + 600 * MIN)
        prs = [pr(1, sim.clock - 100 * MIN, "high"), pr(2, sim.clock - 99 * MIN)]
        sim.sweep(gh_of(prs))
        sim.clock += 3 * HOUR
        sim.sweep(gh_of([pr(2, T0), pr(3, sim.clock - 90 * MIN)], {1: closed(sim.clock - HOUR, 3, True)}))
        sim.clock += 3 * HOUR
        sim.sweep(gh_of([pr(2, T0), pr(3, T0)], {1: closed(sim.clock - 6 * HOUR, 3, True)}))
        sim.clock += 3 * HOUR
        sim.sweep(gh_of([], {1: closed(T0), 2: merged(sim.clock - HOUR), 3: closed(sim.clock - HOUR)}))
        thread = sim.thread_list()[0]
        allowed = ALLOWED
        for msg in thread["replies"]:
            if msg["user"] != HOB:
                continue
            text = msg["text"]
            if text.startswith(f"<@{SEV}> "):
                self.assertEqual(text.count("<@"), 1, text)  # a command goes alone
                continue
            self.assertTrue(sweep.is_severino_safe(text, allowed), text)
            if not text.startswith(("<@", "<!")):
                self.assertNotIn("<@", text)
        self.assertTrue(any(m["text"] == f"<@{SEV}> done" for m in thread["replies"]))

    def test_unsafe_shapes_are_detected(self):
        for bad in (
            "ver @severino agora",
            "<https://map/x|MAP-1> x",
            "[MAP-1] x",
            "/browse/MAP-1",
            "/tarefas/12",
            f"nota <@{PERSON}>",
        ):
            self.assertFalse(sweep.is_severino_safe(bad), bad)


class DryRunSummary(unittest.TestCase):
    def test_summaries_hold_actions_and_numbers_only(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([1, 2])
        sim.tag(root, [1, 2])
        sim.clock += HOUR
        gh = gh_of([pr(2, T0)], {1: closed(sim.clock - 40 * MIN, 9, True)})
        gh["open"].append(pr(9, sim.clock - 90 * MIN))
        plans = sim.plan(gh)
        self.assertTrue(plans)
        for entry in plans:
            for action in entry["actions"]:
                line = sweep.action_summary(action)
                for forbidden in ("<", ">", "@", "`", "http", "Card do", "fechado", "entrou", "PR #", "faça"):
                    self.assertNotIn(forbidden, line)
                self.assertRegex(line, r"^[a-z_]+( [a-z_]+=[#\w,]+)*$")
        update = actions(plans, "update")[0]
        self.assertEqual(sweep.action_summary(update), "update prs=#1,#9 lines=2")

    def test_open_card_summary(self):
        action = {"type": "open_card", "prs": [3, 4], "priority": "low", "text": "secret"}
        self.assertEqual(sweep.action_summary(action), "open_card priority=low prs=#3,#4")


class MultipleCards(unittest.TestCase):
    def test_only_the_newest_live_card_receives_joins(self):
        sim = Sim(T0 + 600 * MIN)
        older = sim.new_card([1])
        sim.hob(older, sweep.line_closed(CFG, 1))
        newer = sim.new_card([2])
        sim.tag(newer, [2])
        sim.clock += HOUR
        gh = gh_of([pr(2, T0), pr(3, sim.clock - 90 * MIN)], {1: closed(T0 + 10 * MIN)})
        plans = sim.plan(gh)
        by_card = {e["card"]: e for e in plans}
        self.assertIn(newer, by_card)
        self.assertEqual(
            [line for a in actions([by_card[newer]], "update") for line in a["lines"]],
            [sweep.line_joined(CFG, 3, "medium")],
        )
        self.assertEqual(types([by_card[older]]), ["update", "end"])  # its end line, then the command

    def test_terminal_cards_are_ignored_and_a_new_one_opens(self):
        sim = Sim(T0 + 600 * MIN)
        old = sim.new_card([1])
        sim.hob(old, f"{sweep.line_merged(CFG, 1)}\n{sweep.END_DONE}")
        sim.sev(old, "📝 *Resumo da atividade* <https://map.example/t/7|MAP-7>:\n\nx")
        sim.clock += HOUR
        plans = sim.plan(gh_of([pr(2, sim.clock - 90 * MIN)]))
        self.assertEqual(types(plans), ["open_card"])

    def test_foreign_threads_are_ignored(self):
        sim = Sim(T0 + 600 * MIN)
        sim.root("bom dia, time", user=PERSON)
        sim.root(f"<@{SEV}> outro assunto", user=HOB)
        self.assertEqual(sim.plan(gh_of()), [])


class OwnerBeforeDone(unittest.TestCase):
    """Severino refuses `done` on a card nobody owns; Noro assigns on any tag, even with nothing open."""

    def test_the_assignment_reply_is_parsed_with_an_anchored_matcher(self):
        good = "<https://map.example/t/7|MAP-7> atribuída para: <@U0NORO> 👤"
        self.assertTrue(sweep.SEV_ASSIGNED.fullmatch(good))
        for bad in (
            "<https://map.example/t/7|MAP-7> já está atribuída para *Noro*. Iniciando sem alterar o responsável.",
            "ok: " + good,
            good + " e mais",
            "atribuída para: <@U0NORO> 👤",
        ):
            self.assertFalse(sweep.SEV_ASSIGNED.fullmatch(bad), bad)
        sim = Sim()
        root = sim.new_card([1], assigned=False)
        sim.reply(root, PERSON, good)  # a look-alike by a person
        self.assertFalse(sweep.parse_thread(CFG, sim.thread_list()[0]).assigned)
        sim.assign(root)
        self.assertTrue(sweep.parse_thread(CFG, sim.thread_list()[0]).assigned)

    def test_an_assignment_echo_does_not_make_the_card_owned(self):
        # Mutant assigned_parse: `"atribuída para" in text` instead of the anchored matcher.
        sim = Sim()
        root = sim.new_card([1], assigned=False)
        sim.sev(root, "Label inválida: `atribuída para`. Use uma das labels primárias: security.")
        self.assertFalse(sweep.parse_thread(CFG, sim.thread_list()[0]).assigned)

    def test_the_owner_tag_budget_counts_only_the_tags_after_the_last_member_line(self):
        # Mutant owner_epoch: counting every tag of the card's life plans `done` straight away.
        sim = Sim(T0 + 600 * MIN)
        sim.noro_assigns = False
        root = sim.new_card([1, 2], assigned=False)
        sim.tag(root, [1, 2])
        sim.tag(root, [1, 2], kind="retry")
        sim.tag(root, [1, 2], kind="retry")
        sim.hob(root, sweep.line_merged(CFG, 1))
        sim.hob(root, sweep.line_merged(CFG, 2))
        sim.clock += 3 * HOUR
        gh = gh_of([], {1: merged(sim.clock - 40 * MIN), 2: merged(sim.clock - 40 * MIN)})
        plans = sim.plan(gh)
        self.assertEqual(types(plans), ["tag"])
        self.assertEqual(actions(plans, "tag")[0]["kind"], "retry")

    def test_a_never_tagged_merged_card_is_tagged_then_done(self):
        sim = Sim(T0 + 600 * MIN)
        sim.new_card([1], assigned=False)
        sim.clock += HOUR
        gh = gh_of([], {1: merged(sim.clock - 40 * MIN)})
        plans = sim.plan(gh)
        self.assertEqual(types(plans), ["update", "tag"])
        self.assertIsNone(actions(plans, "update")[0]["end_line"])
        tag = actions(plans, "tag")[0]
        self.assertEqual((tag["kind"], tag["prs"]), ("first", [1]))
        done = sim.sweep(gh)  # Noro (the sim) assigns the card after the tag
        self.assertEqual([k for k, _ in done], ["update", "tag"])
        sim.clock += 5 * MIN
        done = sim.sweep(gh)
        self.assertEqual([k for k, _ in done], ["update", "end"])
        self.assertEqual(done[0][1]["end_line"], sweep.END_DONE)
        self.assertEqual(done[1][1]["command"], "done")

    def test_an_unowned_card_is_retried_after_the_busy_window_then_done_is_tried_anyway(self):
        sim = Sim(T0 + 600 * MIN)
        sim.new_card([1], assigned=False)
        sim.noro_assigns = False
        sim.clock += HOUR
        gh = gh_of([], {1: merged(sim.clock - 40 * MIN)})
        self.assertEqual([k for k, _ in sim.sweep(gh)], ["update", "tag"])
        sim.clock += 30 * MIN
        self.assertEqual(sim.sweep(gh), [])  # the tag is inside busy_hours
        done = []
        for _ in range(3):
            sim.clock += 3 * HOUR
            done.append(sim.sweep(gh))
        self.assertEqual([[(k, a.get("kind")) for k, a in run if k == "tag"] for run in done[:2]], [[("tag", "retry")]] * 2)
        self.assertEqual([k for k, _ in done[2]], ["update", "end"])  # the tags are used up: done is tried anyway
        self.assertEqual(done[2][1][1]["command"], "done")
        self.assertEqual(len(sweep.parse_thread(CFG, sim.thread_list()[0]).tags), 3)

    def test_an_all_closed_card_is_deleted_without_a_tag(self):
        # Severino's delete handler never reads the assignee, so `delete` needs no owner.
        sim = Sim(T0 + 600 * MIN)
        sim.new_card([1], assigned=False)
        sim.clock += HOUR
        plans = sim.plan(gh_of([], {1: closed(sim.clock - 40 * MIN)}))
        self.assertEqual(types(plans), ["update", "end"])
        self.assertEqual(actions(plans, "end")[0]["command"], "delete")


class EndEpochs(unittest.TestCase):
    """End attempts and end alerts are counted per end epoch: a member line starts a fresh budget."""

    def test_three_refused_ends_and_an_alert_then_a_join_and_a_merge_end_again(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([139])
        sim.tag(root, [139])
        sim.sev_end = "refuse"
        sim.clock += HOUR
        old = gh_of([], {139: merged(sim.clock - 40 * MIN)})
        self.assertEqual([k for k, _ in sim.sweep(old)], ["update", "end"])
        for _ in range(2):
            sim.clock += HOUR
            self.assertEqual([k for k, _ in sim.sweep(old)], ["end"])
        sim.clock += HOUR
        self.assertEqual([(k, a["key"]) for k, a in sim.sweep(old)], [("alert", "done")])
        sim.clock += HOUR
        self.assertEqual(sim.sweep(old), [])
        # Days later #150 joins and is tagged, is analysed and merges; Severino works again.
        sim.sev_end = "ok"
        sim.clock += 72 * HOUR
        joined = gh_of([pr(150, sim.clock - 90 * MIN)], old["known"])
        self.assertEqual([k for k, _ in sim.sweep(joined)], ["update", "tag"])
        sim.reply(root, REV, f"Resultado: A\n<{url(150)}|example#150> @ abc1234")
        sim.clock += 3 * HOUR
        both = gh_of([], {139: old["known"][139], 150: merged(sim.clock - 40 * MIN)})
        done = sim.sweep(both)
        self.assertEqual([k for k, _ in done], ["update", "end"])
        self.assertEqual((done[0][1]["end_line"], done[1][1]["attempt"]), (sweep.END_DONE, 1))

    def test_a_second_epoch_that_is_refused_again_gets_its_own_alert(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([139])
        sim.tag(root, [139])
        sim.sev_end = "refuse"
        sim.clock += HOUR
        old = gh_of([], {139: merged(sim.clock - 40 * MIN)})
        sim.sweep(old)
        for _ in range(2):
            sim.clock += HOUR
            sim.sweep(old)
        sim.clock += HOUR
        self.assertEqual([(k, a["key"]) for k, a in sim.sweep(old)], [("alert", "done")])
        sim.clock += 72 * HOUR
        sim.sweep(gh_of([pr(150, sim.clock - 90 * MIN)], old["known"]))
        sim.reply(root, REV, f"Resultado: A\n<{url(150)}|example#150> @ abc1234")
        sim.clock += 3 * HOUR
        both = gh_of([], {139: old["known"][139], 150: merged(sim.clock - 40 * MIN)})
        self.assertEqual([k for k, _ in sim.sweep(both)], ["update", "end"])
        for _ in range(2):
            sim.clock += HOUR
            self.assertEqual([k for k, _ in sim.sweep(both)], ["end"])
        sim.clock += HOUR
        self.assertEqual([(k, a["key"]) for k, a in sim.sweep(both)], [("alert", "done")])

    def test_a_close_first_seen_inside_the_quiet_window_still_gets_the_end_line_after_it(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([1])
        sim.tag(root, [1])
        sim.sev_end = "refuse"
        sim.clock += HOUR
        known = {1: merged(sim.clock - 40 * MIN)}
        self.assertEqual([k for k, _ in sim.sweep(gh_of([], known))], ["update", "end"])
        sim.clock += HOUR
        sim.hob(root, sweep.line_joined(CFG, 2, "medium"))
        sim.tag(root, [2], "later")
        sim.reply(root, REV, f"Resultado: A\n<{url(2)}|example#2> @ abc1234")
        sim.clock += HOUR
        known[2] = closed(sim.clock - 5 * MIN)  # first seen inside the quiet window: only the line goes out
        self.assertEqual([(k, a.get("end_line")) for k, a in sim.sweep(gh_of([], known))], [("update", None)])
        sim.clock += 30 * MIN
        plans = sim.plan(gh_of([], known))
        self.assertEqual(types(plans), ["update", "end"])
        self.assertEqual(actions(plans, "update")[0]["end_line"], sweep.END_DONE)
        self.assertEqual(actions(plans, "end")[0]["attempt"], 1)

    def test_a_refused_end_then_a_join_and_a_new_close_posts_the_end_line_again(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([1])
        sim.tag(root, [1])
        sim.sev_end = "refuse"
        sim.clock += HOUR
        known = {1: merged(sim.clock - 40 * MIN)}
        self.assertEqual([k for k, _ in sim.sweep(gh_of([], known))], ["update", "end"])
        sim.clock += HOUR
        sim.hob(root, sweep.line_joined(CFG, 2, "medium"))
        sim.tag(root, [2], "later")
        sim.reply(root, REV, f"Resultado: A\n<{url(2)}|example#2> @ abc1234")
        sim.clock += HOUR
        known[2] = closed(sim.clock - 40 * MIN)
        plans = sim.plan(gh_of([], known))
        update = actions(plans, "update")[0]
        self.assertEqual(update["lines"], [sweep.line_closed(CFG, 2)])
        self.assertEqual(update["end_line"], sweep.END_DONE)
        self.assertEqual(actions(plans, "end")[0]["attempt"], 1)

    def test_the_end_command_is_not_resent_within_the_resend_gap(self):
        sim = Sim(T0 + 600 * MIN)
        sim.new_card([1])
        sim.sev_end = "refuse"
        sim.clock += HOUR
        gh = gh_of([], {1: merged(sim.clock - 40 * MIN)})
        self.assertEqual([k for k, _ in sim.sweep(gh)], ["update", "end"])
        sim.clock += 5 * MIN
        self.assertEqual(sim.plan(gh), [])
        sim.clock += 6 * MIN
        self.assertEqual(types(sim.plan(gh)), ["end"])


class PlannerEdges(unittest.TestCase):
    def test_readopted_prs_neither_start_nor_shorten_the_quiet_window(self):
        sim = Sim(T0 + 600 * MIN)
        old = sim.new_card([139])
        sim.tag(old, [139])
        sim.react(old, "done-2")  # a person ended the card with #139 open: it is re-adopted
        sim.clock += 48 * HOUR
        gh = gh_of([pr(139, T0), pr(150, sim.clock - 2 * MIN)])
        self.assertEqual(sim.plan(gh), [])  # #139 is far older than the 3 h cap, yet nothing opens
        gh = gh_of([pr(139, T0)])
        self.assertEqual(sim.plan(gh), [])  # a re-adopted PR alone never opens a card
        sim.clock += 20 * MIN
        gh = gh_of([pr(139, T0), pr(150, sim.clock - 22 * MIN)])
        plans = sim.plan(gh)
        self.assertEqual([(a["type"], a["prs"]) for a in plans[0]["actions"]], [("open_card", [139, 150])])

    def test_a_readopted_pr_joins_the_card_with_the_first_normal_pr_that_is_ready(self):
        sim = Sim(T0 + 600 * MIN)
        old = sim.new_card([139])
        sim.react(old, "done-2")
        live = sim.new_card([7])
        sim.tag(live, [7])
        sim.reply(live, REV, f"Resultado: A\n<{url(7)}|example#7> @ abc1234")
        sim.clock += 48 * HOUR
        gh = gh_of([pr(7, T0), pr(139, T0), pr(150, sim.clock - 2 * MIN)])
        self.assertEqual(actions(sim.plan(gh), "update")[0]["prs"], [139])  # tracked-only at once; #150 waits
        sim.clock += 20 * MIN
        gh = gh_of([pr(7, T0), pr(139, T0), pr(150, sim.clock - 22 * MIN)])
        update = actions(sim.plan(gh), "update")[0]
        self.assertEqual(update["prs"], [139, 150])

    def test_a_normal_readopted_pr_joins_a_live_target_alone_and_its_close_ends_the_card(self):
        sim = Sim(T0 + 600 * MIN)
        legacy = sim.new_card([123])
        sim.tag(legacy, [123])
        sim.react(legacy, "done-2")  # a person ended it with #123 open: re-adopted
        live = sim.new_card([150])
        sim.tag(live, [150])
        sim.clock += 3 * HOUR
        known = {150: merged(sim.clock - 90 * MIN)}
        gh = gh_of([pr(123, T0)], known)
        done = sim.sweep(gh)
        joined = [line for k, a in done if k == "update" for line in a["lines"] if "PR #123" in line]
        self.assertEqual(len(joined), 1)
        self.assertIn("entrou", joined[0])
        self.assertNotIn("open_card", [k for k, _ in done])
        self.assertEqual(sim.plan(gh), [])  # held open by #123, with the line in the thread
        sim.clock += HOUR
        gh = gh_of([], known | {123: merged(sim.clock - 40 * MIN)})
        self.assertEqual([k for k, _ in sim.sweep(gh)], ["update", "end"])

    def test_an_older_live_card_gets_no_tags_retries_or_alerts(self):
        sim = Sim(T0 + 600 * MIN)
        older = sim.new_card([1, 2])
        sim.tag(older, [1])  # #2 never tagged here; #1 tagged and retried long ago without progress
        sim.clock += 3 * HOUR
        sim.tag(older, [1], "retry")
        newer = sim.new_card([3])
        sim.tag(newer, [3])
        sim.clock += 5 * HOUR
        gh = gh_of([pr(1, T0), pr(2, T0), pr(3, T0)])
        plans = sim.plan(gh)
        self.assertEqual([e["card"] for e in plans if e["card"] == older], [])  # no retry, no watchdog alert
        self.assertEqual(sorted(a["prs"][0] for a in actions(plans, "tag")), [3])  # only the target retries
        sim.clock += HOUR
        gh = gh_of([pr(1, T0), pr(3, T0)], {2: closed(sim.clock - 90 * MIN)})
        entries = [e for e in sim.plan(gh) if e["card"] == older]
        self.assertEqual(len(entries), 1)  # the close line of #2
        self.assertEqual({a["type"] for a in entries[0]["actions"]} - {"update", "end"}, set())

    def test_an_unconfirmed_legacy_card_gets_no_lines_and_no_end(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.root(
            f"<@{SEV}> bump foo from 1 to 2 <{url(5)}|PR #5>\nOpened by <https://github.com/apps/dependabot|dependabot[bot]>"
        )
        sim.hob(root, f"<@{SEV}> medium")  # Severino never confirmed the task
        sim.clock += HOUR
        self.assertEqual(sim.plan(gh_of([], {5: merged(sim.clock - 40 * MIN)})), [])

    def test_a_confirmed_but_unlabelled_legacy_card_gets_no_lines_and_no_end(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.root(
            f"<@{SEV}> bump foo from 1 to 2 <{url(5)}|PR #5>\nOpened by <https://github.com/apps/dependabot|dependabot[bot]>"
        )
        sim.hob(root, f"<@{SEV}> medium")
        sim.sev(root, "Tarefa criada ✅\n• <https://map.example/t/9|MAP-9>")
        sim.clock += HOUR
        self.assertEqual(sim.plan(gh_of([], {5: merged(sim.clock - 40 * MIN)})), [])


class CreateAlerts(unittest.TestCase):
    def test_severino_never_answered_the_first_message(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.root(sweep.first_message(CFG, [1, 2]))
        sim.clock += 3 * HOUR
        gh = gh_of([pr(1, T0), pr(2, T0)])
        alert = actions(sim.plan(gh), "alert")[0]
        self.assertEqual(alert["key"], "create")
        text = alert["text"]
        self.assertIn("não respondeu à primeira mensagem", text)
        self.assertIn("não há tarefa no Map", text)
        self.assertIn("criar a tarefa nesta thread", text)
        self.assertIn("apagar a primeira mensagem", text)
        self.assertNotIn("tentativas", text)
        self.assertNotIn("encerr", text)
        self.assertTrue(sweep.is_severino_safe(text, {f"<!subteam^{ALERT}>"}))
        sim.hob(root, text)
        sim.clock += HOUR
        self.assertEqual(sim.plan(gh), [])  # once
        # Deleting the first message makes its PRs unplaced again: the next sweep opens another card.
        del sim.threads[root]
        plans = sim.plan(gh)
        self.assertEqual([(a["type"], a["prs"]) for a in plans[0]["actions"]], [("open_card", [1, 2])])

    def test_attempts_that_ran_out(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.root(sweep.first_message(CFG, [1]))
        sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        for _ in range(3):
            sim.hob(root, f"<@{SEV}> medium")
            sim.sev(root, NO_PENDING)
        sim.clock += HOUR
        alert = actions(sim.plan(gh_of([pr(1, T0)])), "alert")[0]
        text = alert["text"]
        self.assertIn("não confirmou a criação da tarefa deste card depois de três tentativas", text)
        self.assertIn("criar a tarefa nesta thread ou apagar a primeira mensagem", text)
        self.assertTrue(sweep.is_severino_safe(text, {f"<!subteam^{ALERT}>"}))
        sim.hob(root, text)
        self.assertEqual(sweep._alert_key(text), "create")
        self.assertEqual(sim.plan(gh_of([pr(1, T0)])), [])

    def test_both_variants_parse_as_create(self):
        for silent in (True, False):
            self.assertEqual(sweep._alert_key(sweep.alert_command_text(CFG, "create", silent)), "create")


# =============================================================================================================
# Layer 3: collect and execute against a fake GitHub and a fake Slack
# =============================================================================================================

SLACK_TOKEN = "xoxb-test-secret-token"
GH_TOKEN = "ghs_test_secret_token"
BOT = {"login": "dependabot[bot]", "id": 49699333, "type": "Bot"}
HUMAN = {"login": "someone", "id": 7, "type": "User"}
IMPOSTOR = {"login": "dependabot[bot]", "id": 1234, "type": "Bot"}
CHANNEL_ID = "C0DEVOPS01"
ENV = {
    "GITHUB_REPOSITORY": REPO,
    "SLACK_TOKEN": SLACK_TOKEN,
    "GH_TOKEN": GH_TOKEN,
    "CHANNEL": "#devops",
    "AGENT": AGENT,
    "REVIEWER": REV,
    "ALERT": ALERT,
    "SEVERINO": SEV,
    "CLASSIFICATION": "security",
    "VERSION_UPDATES_BRANCH": "develop",
}


def iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def gh_pr(n, created, user=BOT, head=REPO, base=REPO, base_ref="develop", updated=None, state="open", merged_at=None,
          closed_at=None):
    return {
        "number": n,
        "user": user,
        "state": state,
        "head": {"repo": {"full_name": head} if head else None, "sha": f"{n:040x}"},
        "base": {"repo": {"full_name": base}, "ref": base_ref},
        "created_at": iso(created),
        "updated_at": iso(updated or created),
        "merged_at": iso(merged_at) if merged_at else None,
        "closed_at": iso(closed_at) if closed_at else None,
        "title": "SECRET-TITLE",
        "body": "SECRET-BODY",
    }


SEV_HELP_TEXT = "🤖 *Comandos do Severino:*\n\n*Criação de Tarefas:*\n • `@severino [descrição da tarefa]` - Criar nova tarefa"


class World:
    """A fake GitHub and a fake Slack (storage is `Sim`) with a scripted Severino and one clock for everything."""

    def __init__(self):
        self.sim = Sim(T0 + 600 * MIN)
        self.open, self.closed, self.pulls = [], [], {}
        self.comments, self.events, self.messages = {}, {}, {}
        self.gh_paths, self.slack_methods, self.posts = [], [], []
        self.fail_path = None
        self.open_reads = 0
        self.on_open_read = None
        self.priority_words = 0
        self.severino = "auto"  # auto | no_pending | has_task | no_label (any other value: Severino says nothing)
        self.fail_thread = None
        self.post_times = []
        self.reply_page = None  # page size of conversations.replies reads (without `oldest`); None: one page
        self.waits = 0  # conversations.replies polls of the executor's waits (they carry `oldest`)
        self.groups = [{"id": ALERT, "handle": "devops", "name": "DevOps", "date_delete": 0}]

    # -- GitHub --
    def gh_get(self, token, path, params=None):
        assert token == GH_TOKEN
        self.gh_paths.append(path)
        if self.fail_path and self.fail_path in path:
            raise sweep.SweepError("GitHub refused a read (HTTP 500).")
        params = params or {}
        base = f"/repos/{REPO}"
        if path == f"{base}/pulls":
            if params["state"] == "open":
                self.open_reads += 1
                if self.on_open_read:
                    self.on_open_read(self.open_reads)
                rows = self.open
            else:
                rows = sorted(self.closed, key=lambda p: p["updated_at"], reverse=True)
            size, page = int(params["per_page"]), int(params["page"])
            return rows[(page - 1) * size : page * size]
        match = re.fullmatch(base + r"/pulls/(\d+)", path)
        if match:
            return self.pulls[int(match.group(1))]
        match = re.fullmatch(base + r"/commits/([0-9a-f]{40})", path)
        if match:
            return {"commit": {"message": self.messages.get(int(match.group(1), 16), "bump\n")}}
        match = re.fullmatch(base + r"/issues/(\d+)/(comments|events)", path)
        if match:
            rows = (self.comments if match.group(2) == "comments" else self.events).get(int(match.group(1)), [])
            size, page = int(params["per_page"]), int(params["page"])
            return rows[(page - 1) * size : page * size]
        raise AssertionError(f"unexpected GitHub route {path}")

    # -- Slack --
    def http_post(self, method, token, params):
        assert token == SLACK_TOKEN
        self.slack_methods.append(method)
        sim = self.sim
        if method == "auth.test":
            return {"ok": True, "user_id": HOB}
        if method == "conversations.list":
            return {"ok": True, "channels": [{"name": "devops", "id": CHANNEL_ID}]}
        if method == "users.list":
            return {"ok": True, "members": []}
        if method == "usergroups.list":
            return {"ok": True, "usergroups": self.groups}
        assert params.get("channel") == CHANNEL_ID
        if method == "conversations.history":
            roots = sorted((t["root"] for t in sim.threads.values()), key=lambda m: -float(m["ts"]))
            assert "oldest" not in params  # history-days must not limit the search for the newest card
            start, size = int(params.get("cursor") or 0), int(params["limit"])
            answer = {"ok": True, "messages": roots[start : start + size]}
            if start + size < len(roots):
                answer["response_metadata"] = {"next_cursor": str(start + size)}
            return answer
        if method == "conversations.replies":
            if params.get("oldest"):
                self.waits += 1
            thread = sim.threads[params["ts"]]
            messages = [thread["root"]] + thread["replies"]
            if params.get("oldest"):
                messages = [m for m in messages if float(m["ts"]) > float(params["oldest"])]
                messages = messages[: int(params["limit"])]  # Slack returns at most `limit`, oldest first
            elif self.reply_page:
                start, size = int(params.get("cursor") or 0), self.reply_page
                answer = {"ok": True, "messages": messages[start : start + size]}
                if start + size < len(messages):
                    answer["response_metadata"] = {"next_cursor": str(start + size)}
                return answer
            return {"ok": True, "messages": messages}
        if method == "chat.postMessage":
            return self._post(params)
        raise AssertionError(f"unexpected Slack method {method}")

    def _post(self, params):
        sim, text, thread = self.sim, params["text"], params.get("thread_ts")
        if thread and thread == self.fail_thread:
            return {"ok": False, "error": "channel_not_found"}
        self.posts.append((thread, text))
        self.post_times.append(sim.clock)
        ts = sim.hob(thread, text) if thread else sim.root(text)
        root = thread or ts
        if self.severino == "no_pending":
            if not thread:
                sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
            elif re.fullmatch(rf"<@{SEV}> (low|medium|high|urgent)", text):
                sim.sev(root, NO_PENDING)
        elif self.severino in ("impostor", "impostor_label"):
            # Severino asks, then stays silent; a person posts the text of a confirmation (and of a label answer).
            fake_task = "Tarefa criada ✅\n• <https://map.example/t/9|MAP-9>"
            fake_label = "<https://map.example/t/9|MAP-9> classificada como `security`."
            if not thread:
                sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
            elif re.fullmatch(rf"<@{SEV}> (low|medium|high|urgent)", text):
                if self.severino == "impostor":
                    sim.reply(root, "U0PERSON", fake_task)
                else:
                    sim.sev(root, fake_task)
            elif text == f"<@{SEV}> label security":
                sim.reply(root, "U0PERSON", fake_label)
        elif self.severino == "has_task":
            if not thread:
                sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
            elif re.fullmatch(rf"<@{SEV}> (low|medium|high|urgent)", text):
                sim.sev(root, SEV_HELP_TEXT)  # a mapped thread answers a priority word with the help text
            elif re.fullmatch(rf"<@{SEV}> convert to task (low|medium|high|urgent)", text):
                sim.sev(root, "Esta thread já tem uma tarefa: <https://map.example/t/1|MAP-1>")
            elif text == f"<@{SEV}> label security":
                sim.sev(root, "<https://map.example/t/1|MAP-1> classificada como `security`.")
        elif self.severino == "person_help":
            # A person mentions Severino and Severino helps them while the convert is in flight; then the task.
            if re.fullmatch(rf"<@{SEV}> convert to task (low|medium|high|urgent)", text):
                sim.reply(root, PERSON, f"<@{SEV}> help")
                sim.sev(root, SEV_HELP_TEXT)
                sim.sev(root, "Tarefa criada ✅\n• <https://map.example/t/1|MAP-1>")
            elif text == f"<@{SEV}> label security":
                sim.sev(root, "<https://map.example/t/1|MAP-1> classificada como `security`.")
        elif self.severino == "pending_task":
            # Severino holds the pending task: a convert is answered with "aguardando prioridade", a priority word
            # creates the task.
            if re.fullmatch(rf"<@{SEV}> convert to task (low|medium|high|urgent)", text):
                sim.sev(root, PENDING)
            elif re.fullmatch(rf"<@{SEV}> (low|medium|high|urgent)", text):
                sim.sev(root, "Tarefa criada ✅\n• <https://map.example/t/1|MAP-1>")
            elif text == f"<@{SEV}> label security":
                sim.sev(root, "<https://map.example/t/1|MAP-1> classificada como `security`.")
        elif self.severino == "person_no_pending":
            # While the convert is in flight a person sends a priority word and Severino answers THEM with "Nenhuma
            # tarefa pendente"; the convert itself is then confirmed.
            if re.fullmatch(rf"<@{SEV}> convert to task (low|medium|high|urgent)", text):
                sim.reply(root, PERSON, f"<@{SEV}> high")
                sim.sev(root, NO_PENDING)
                sim.sev(root, "Tarefa criada ✅\n• <https://map.example/t/1|MAP-1>")
            elif text == f"<@{SEV}> label security":
                sim.sev(root, "<https://map.example/t/1|MAP-1> classificada como `security`.")
        elif self.severino == "slow_create_person_help":
            # Hob-bot's priority word starts a slow create; meanwhile a person mentions Severino, who helps them,
            # and only then does "Tarefa criada" land.
            if re.fullmatch(rf"<@{SEV}> (low|medium|high|urgent)", text):
                sim.reply(root, PERSON, f"<@{SEV}> help")
                sim.sev(root, SEV_HELP_TEXT)
                sim.sev(root, "Tarefa criada ✅\n• <https://map.example/t/1|MAP-1>")
            elif text == f"<@{SEV}> label security":
                sim.sev(root, "<https://map.example/t/1|MAP-1> classificada como `security`.")
            elif re.fullmatch(rf"<@{SEV}> convert to task (low|medium|high|urgent)", text):
                sim.sev(root, PENDING)
        elif self.severino in ("slow_create_plain_help", "help_after_answer"):
            # Severino's help for a person lands after Hob-bot's priority word (the person's plain-text `@severino
            # help` came in mid-create, or just before the word), then the task.
            if re.fullmatch(rf"<@{SEV}> (low|medium|high|urgent)", text):
                if self.severino == "slow_create_plain_help":
                    sim.reply(root, PERSON, "@Severino help")
                sim.sev(root, SEV_HELP_TEXT)
                sim.sev(root, "Tarefa criada ✅\n• <https://map.example/t/1|MAP-1>")
            elif text == f"<@{SEV}> label security":
                sim.sev(root, "<https://map.example/t/1|MAP-1> classificada como `security`.")
        elif self.severino == "person_answers_pending":
            # The convert gets "aguardando prioridade" while a person's own priority answer is creating the task.
            if re.fullmatch(rf"<@{SEV}> convert to task (low|medium|high|urgent)", text):
                sim.reply(root, PERSON, f"<@{SEV}> high")
                sim.sev(root, PENDING)
            elif re.fullmatch(rf"<@{SEV}> (low|medium|high|urgent)", text):
                sim.sev(root, "Tarefa criada ✅\n• <https://map.example/t/1|MAP-1>")
            elif text == f"<@{SEV}> label security":
                sim.sev(root, "<https://map.example/t/1|MAP-1> classificada como `security`.")
        elif self.severino == "pending_then_person":
            # The convert gets "aguardando prioridade" and a person's priority answer lands right after it, before
            # the next poll: both are in one poll page, Severino's first.
            if re.fullmatch(rf"<@{SEV}> convert to task (low|medium|high|urgent)", text):
                sim.sev(root, PENDING)
                sim.reply(root, PERSON, f"<@{SEV}> high")
            elif re.fullmatch(rf"<@{SEV}> (low|medium|high|urgent)", text):
                sim.sev(root, "Tarefa criada ✅\n• <https://map.example/t/1|MAP-1>")
            elif text == f"<@{SEV}> label security":
                sim.sev(root, "<https://map.example/t/1|MAP-1> classificada como `security`.")
        elif self.severino == "help_then_pending":
            # The first priority word gets the help, the convert gets "aguardando prioridade" (a create still
            # holds the pending entry), the next priority word creates the task.
            if re.fullmatch(rf"<@{SEV}> convert to task (low|medium|high|urgent)", text):
                sim.sev(root, PENDING)
            elif re.fullmatch(rf"<@{SEV}> (low|medium|high|urgent)", text):
                self.priority_words += 1
                sim.sev(root, SEV_HELP_TEXT if self.priority_words == 1 else "Tarefa criada ✅\n• <https://map.example/t/1|MAP-1>")
            elif text == f"<@{SEV}> label security":
                sim.sev(root, "<https://map.example/t/1|MAP-1> classificada como `security`.")
        elif self.severino == "no_label":
            if not thread:
                sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
            elif re.fullmatch(rf"<@{SEV}> (low|medium|high|urgent)", text):
                sim.sev(root, "Tarefa criada ✅\n• <https://map.example/t/1|MAP-1>")
        elif self.severino == "auto":
            if not thread:
                sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
            elif re.fullmatch(rf"<@{SEV}> (low|medium|high|urgent)", text):
                sim.sev(root, "Tarefa criada ✅\n• <https://map.example/t/1|MAP-1>")
            elif text == f"<@{SEV}> label security":
                sim.sev(root, "<https://map.example/t/1|MAP-1> classificada como `security`.")
            elif re.fullmatch(rf"<@{SEV}> convert to task (low|medium|high|urgent)", text):
                sim.sev(root, "Tarefa criada ✅\n• <https://map.example/t/1|MAP-1>")
            elif text == f"<@{SEV}> done":
                sim.sev(root, "📝 *Resumo da atividade* <https://map.example/t/1|MAP-1>:\n\nok")
            elif text == f"<@{SEV}> delete":
                sim.sev(root, "O card <https://map.example/t/1|MAP-1> foi deletado :deleted:")
        return {"ok": True, "ts": ts, "channel": CHANNEL_ID}

    # -- running --
    def sleep(self, seconds):
        self.sim.clock += seconds

    def patches(self):
        return mock.patch.multiple(
            sweep,
            gh_get=self.gh_get,
            http_post=self.http_post,
            sleep=self.sleep,
            monotonic=lambda: self.sim.clock,
            clock=lambda: self.sim.clock,
            GH_PER_PAGE=2,
            HISTORY_LIMIT=2,
        )

    def run(self, **overrides):
        """(exit code, outputs, log). A SweepError of the sweep itself propagates."""
        env = dict(ENV, **overrides)
        buffer = io.StringIO()
        with self.patches(), contextlib.redirect_stdout(buffer):
            code, outputs = sweep.run(sweep.read_config(env))
        return code, outputs, buffer.getvalue()

    def add_open(self, n, age_min=90, **kwargs):
        self.open.append(gh_pr(n, self.sim.clock - age_min * MIN, **kwargs))


class Collect(unittest.TestCase):
    def collect(self, world, **cfg_over):
        cfg = sweep.read_config(dict(ENV, **cfg_over))
        with world.patches():
            return sweep.collect_github(cfg, world.sim.clock)

    def test_pagination_and_filters(self):
        w = World()
        w.add_open(1)
        w.add_open(2, user=HUMAN)
        w.add_open(3, head="fork/example")
        w.add_open(4, user=IMPOSTOR)
        w.add_open(5)
        w.add_open(6, head=None)
        w.add_open(7, base="other/repo")
        w.add_open(8, base_ref="main")
        gh, closed = self.collect(w)
        self.assertEqual([p["number"] for p in gh["open"]], [1, 5, 8])
        self.assertEqual({p["number"]: p["priority"] for p in gh["open"]}, {1: "medium", 5: "medium", 8: "high"})
        self.assertEqual(closed, [])
        self.assertEqual(sum(1 for path in w.gh_paths if path.endswith("/pulls")), 6)  # 8 rows, 2 a page: 5 open reads, 1 closed

    def test_priority_reads_only_the_last_strict_block(self):
        w = World()
        w.add_open(1)
        w.messages[1] = (
            "Bump x\n\n---\nupdated-dependencies:\n- dependency-name: x\n  dependency-type: direct:production\n"
            "  update-type: version-update:semver-patch\n...\n"
        )
        w.add_open(2, base_ref="main")
        gh, _ = self.collect(w)
        self.assertEqual({p["number"]: p["priority"] for p in gh["open"]}, {1: "low", 2: "high"})
        self.assertNotIn(f"/repos/{REPO}/commits/{2:040x}", w.gh_paths)  # a security update needs no message

    def test_closed_window_stops_at_old_updates(self):
        w = World()
        now = w.sim.clock
        w.closed = [
            gh_pr(1, now - 10 * HOUR, updated=now - 1 * HOUR, state="closed"),
            gh_pr(2, now - 20 * HOUR, updated=now - 5 * HOUR, state="closed", user=HUMAN),
            gh_pr(3, now - 90 * HOUR, updated=now - 80 * HOUR, state="closed"),
            gh_pr(4, now - 99 * HOUR, updated=now - 2 * HOUR - 79 * HOUR, state="closed"),
        ]
        _, closed = self.collect(w, CLOSED_LOOKBACK_HOURS="72")
        self.assertEqual([c["number"] for c in closed], [1])

    def test_github_error_is_a_sweep_error(self):
        w = World()
        w.fail_path = "/pulls"
        with self.assertRaises(sweep.SweepError):
            self.collect(w)

    def lookup(self, world, number=1):
        cfg = sweep.read_config(ENV)
        sim = world.sim
        root = sim.new_card([number])
        gh = {"open": [], "known": {}}
        with world.patches():
            sweep.collect_known(cfg | {"hob": HOB}, gh, sim.thread_list())
        return gh["known"]

    def closed_pull(self, world, n=1):
        world.pulls[n] = gh_pr(n, T0, state="closed", closed_at=T0 + HOUR)
        world.events[n] = [{"event": "closed", "actor": HUMAN}]

    def test_supersede_needs_the_right_author_and_the_exact_body(self):
        w = World()
        self.closed_pull(w)
        w.pulls[2] = gh_pr(2, T0)
        w.comments[1] = [{"user": BOT, "body": "Superseded by #2."}]
        self.assertEqual(self.lookup(w)[1]["superseded_by"], 2)
        for user, body in ((HUMAN, "Superseded by #2."), (IMPOSTOR, "Superseded by #2."),
                           (BOT, "Superseded by #2. Thanks"), (BOT, "Superseded by #1.")):
            w = World()
            self.closed_pull(w)
            w.pulls[2] = gh_pr(2, T0)
            w.comments[1] = [{"user": user, "body": body}]
            self.assertIsNone(self.lookup(w)[1]["superseded_by"], (user, body))

    def test_supersede_target_must_be_a_dependabot_pr_of_the_repo(self):
        w = World()
        self.closed_pull(w)
        w.pulls[2] = gh_pr(2, T0, user=HUMAN)
        w.comments[1] = [{"user": BOT, "body": "Superseded by #2"}]
        self.assertIsNone(self.lookup(w)[1]["superseded_by"])

    def test_closed_by_dependabot_and_merged(self):
        w = World()
        self.closed_pull(w)
        w.events[1] = [{"event": "closed", "actor": BOT}]
        self.assertTrue(self.lookup(w)[1]["by_dependabot"])
        w = World()
        self.closed_pull(w)
        w.events[1] = [{"event": "closed", "actor": IMPOSTOR}]
        self.assertFalse(self.lookup(w)[1]["by_dependabot"])
        w = World()
        w.pulls[1] = gh_pr(1, T0, state="closed", merged_at=T0 + 60, closed_at=T0 + 60)
        self.assertEqual(self.lookup(w)[1]["state"], "merged")


class Execute(unittest.TestCase):
    def test_empty_lists_post_nothing(self):
        w = World()
        code, outputs, log = w.run()
        self.assertEqual((code, outputs["acted"]), (0, "false"))
        self.assertNotIn("chat.postMessage", w.slack_methods)

    def test_github_error_comes_before_any_slack_call(self):
        w = World()
        w.add_open(1)
        w.fail_path = "/commits/"
        with self.assertRaises(sweep.SweepError):
            w.run()
        self.assertEqual(w.slack_methods, [])

    def test_dry_run_posts_nothing_and_prints_no_slack_text(self):
        w = World()
        w.add_open(1)
        w.add_open(2, base_ref="main")
        old = w.sim.new_card([9])
        w.pulls[9] = gh_pr(9, T0, state="closed", closed_at=T0)
        w.sim.sev(old, "private text")
        code, outputs, log = w.run(DRY_RUN="true")
        self.assertEqual(code, 0)
        self.assertNotIn("chat.postMessage", w.slack_methods)
        self.assertEqual(outputs["acted"], "false")
        for forbidden in ("<@", "PR #", "Dependabot em", "Card do repositório", SLACK_TOKEN, GH_TOKEN, "SECRET",
                          "private text", "faça a triagem"):
            self.assertNotIn(forbidden, log)
        self.assertRegex(log, r"dry-run card=\S+ \w+")

    def test_dry_run_plan_lists_actions_with_numbers_only(self):
        w = World()
        w.add_open(1)
        w.add_open(2)
        _, outputs, log = w.run(DRY_RUN="true")
        self.assertIn("dry-run card=new open_card priority=medium prs=#1,#2", log)
        self.assertEqual(outputs["planned-actions"], "1")

    def test_a_new_card_goes_through_severino_then_tags(self):
        w = World()
        w.add_open(1)
        w.add_open(2, base_ref="main")
        code, outputs, log = w.run()
        self.assertEqual(code, 0)
        texts = [t for _, t in w.posts]
        self.assertEqual(texts[0], sweep.first_message(CFG, [1, 2]))
        self.assertEqual(texts[1], f"<@{SEV}> high")
        self.assertEqual(texts[2], f"<@{SEV}> label security")
        self.assertTrue(texts[3].startswith(f"<@{AGENT}> faça a triagem destes PRs"))
        self.assertEqual(len(texts), 4)
        self.assertEqual((outputs["acted"], outputs["posts"], outputs["cards-opened"]), ("true", "4", "1"))
        self.assertTrue(all(b - a >= sweep.POST_GAP_SECONDS for a, b in zip(w.post_times, w.post_times[1:])))
        for forbidden in (SLACK_TOKEN, GH_TOKEN, "SECRET", "<@", "PR #"):
            self.assertNotIn(forbidden, log)

    def test_a_second_sweep_posts_nothing(self):
        w = World()
        w.add_open(1)
        w.run()
        before = len(w.posts)
        w.sim.clock += 30
        code, outputs, _ = w.run()
        self.assertEqual((code, outputs["acted"], len(w.posts)), (0, "false", before))

    def test_a_silent_severino_is_a_bounded_wait_and_a_failed_card(self):
        w = World()
        w.add_open(1)
        w.severino = "silent"
        start = w.sim.clock
        code, outputs, log = w.run()
        self.assertEqual((code, outputs["cards-failed"], outputs["posts"]), (1, "1", "1"))
        self.assertLessEqual(w.sim.clock - start, sweep.WAIT_SECONDS + 2 * sweep.POLL_SECONDS + 10)
        self.assertIn("Timed out", log)

    def test_a_failure_stops_that_card_only(self):
        w = World()
        sim = w.sim
        legacy = sim.legacy_card(5)
        target = sim.new_card([6])
        w.fail_thread = legacy
        w.pulls[5] = gh_pr(5, T0, state="closed", merged_at=w.sim.clock - 5 * HOUR, closed_at=w.sim.clock - 5 * HOUR)
        w.add_open(6, age_min=300)
        w.severino = "auto"
        code, outputs, log = w.run()
        self.assertEqual((code, outputs["cards-failed"]), (1, "1"))
        self.assertTrue(any(t == target and "faça a triagem" in text for t, text in w.posts))
        self.assertFalse(any(t == legacy for t, _ in w.posts))

    def test_the_end_is_checked_against_a_fresh_read(self):
        def build():
            w = World()
            root = w.sim.new_card([1])
            w.sim.tag(root, [1])
            w.pulls[1] = gh_pr(1, T0, state="closed", merged_at=w.sim.clock - 2 * HOUR, closed_at=w.sim.clock - 2 * HOUR)
            w.closed = [w.pulls[1]]
            return w, root

        w, root = build()
        code, outputs, _ = w.run()
        texts = [t for _, t in w.posts]
        self.assertEqual(texts[0], sweep.line_merged(CFG, 1) + "\n" + sweep.END_DONE)
        self.assertEqual(texts[1], f"<@{SEV}> done")
        self.assertEqual((code, outputs["posts"]), (0, "2"))

        w, root = build()
        w.on_open_read = lambda n: w.open.append(gh_pr(9, w.sim.clock - 5 * HOUR)) if n == 2 else None
        w.run()
        texts = [t for _, t in w.posts]
        self.assertNotIn(f"<@{SEV}> done", texts)
        self.assertNotIn(sweep.END_DONE, "\n".join(texts))
        self.assertEqual(texts, [sweep.line_merged(CFG, 1)])

    def test_unsafe_text_is_refused(self):
        cfg = sweep.read_config(ENV) | {"channel_id": CHANNEL_ID, "agent": AGENT}
        runner = sweep.Runner(cfg)
        calls = []
        with mock.patch.object(sweep, "http_post", lambda *a, **k: calls.append(a)):
            with self.assertRaisesRegex(sweep.SweepError, "Refused to post"):
                runner.post("@severino hello")
        self.assertEqual(calls, [])

    def test_a_text_over_the_limit_is_refused(self):
        cfg = sweep.read_config(ENV) | {"channel_id": CHANNEL_ID, "agent": AGENT}
        runner = sweep.Runner(cfg)
        calls = []
        with mock.patch.object(sweep, "http_post", lambda *a, **k: calls.append(a)):
            with self.assertRaisesRegex(sweep.SweepError, "longer than"):
                runner.post("a" * (sweep.MAX_TEXT + 1))
        self.assertEqual(calls, [])


class ColonEmoji(unittest.TestCase):
    """Slack may hand back Severino's Unicode emoji in colon form: every card behaves the same either way."""

    def test_a_new_card_reaches_its_label_and_first_tag_in_one_sweep(self):
        w = World()
        w.sim.colon = True
        w.add_open(1)
        code, outputs, _ = w.run()
        texts = [t for _, t in w.posts]
        self.assertEqual((code, outputs["cards-failed"]), (0, "0"))
        self.assertIn(sweep.cmd_label(CFG), texts)
        self.assertTrue([t for t in texts if t.startswith(f"<@{AGENT}>")])

    def test_a_merged_legacy_card_plans_update_and_end(self):
        sim = Sim(T0 + 600 * MIN)
        sim.colon = True
        sim.legacy_card(5)
        sim.clock += HOUR
        plans = sim.plan(gh_of([], {5: merged(sim.clock - 30 * MIN)}))
        self.assertEqual(types(plans), ["update", "end"])

    def test_an_assigned_card_ends_with_done_and_no_owner_tag(self):
        sim = Sim(T0 + 600 * MIN)
        sim.colon = True
        sim.new_card([1])
        sim.clock += HOUR
        plans = sim.plan(gh_of([], {1: merged(sim.clock - 40 * MIN)}))
        self.assertEqual(types(plans), ["update", "end"])

    def test_a_colon_form_summary_is_terminal(self):
        sim = Sim()
        root = sim.new_card([1])
        sim.colon = True
        sim.sev(root, "📝 *Resumo da atividade* <https://map.example/t/7|MAP-7>:\n\nok")
        self.assertTrue(sweep.parse_thread(CFG, sim.thread_list()[0]).terminal)


class SeverinoEchoes(unittest.TestCase):
    """Severino repeats other people's text and posts AI recaps: only a reply of its exact fixed shape counts."""

    ECHOES = [
        "Label inválida: `foi deletado`. Use uma das labels primárias: security, bug.",
        "Label inválida: `foi movido para *DONE* :done-2:`. Use uma das labels primárias: security, bug.",
        "Label inválida: `x classificada como `security``. Use uma das labels primárias: security, bug.",
        "Label inválida: `Resumo da atividade`. Use uma das labels primárias: security, bug.",
        "📝 *Resumo da Thread - <https://map.example/t/7|MAP-7>*\n\nO card foi deletado e foi movido para *DONE* :x:.",
        "📝 *Resumo da Thread - <https://map.example/t/7|MAP-7>*\n\nTarefa criada ✅\n• <https://map.example/t/8|MAP-8>",
        "📝 *Resumo da Thread - <https://map.example/t/7|MAP-7>*\n\nNenhuma tarefa pendente. qual a prioridade desta tarefa?",
        "O card <https://map.example/t/7|MAP-7> foi movido para *DONE* :done-2: e mais texto",
        "Resumo: O card <https://map.example/t/7|MAP-7> foi deletado :deleted:",
    ]

    def test_echoed_and_recap_text_changes_nothing_on_a_live_card(self):
        sim = Sim()
        root = sim.new_card([1, 2])
        for text in self.ECHOES:
            sim.sev(root, text)
        card = sweep.parse_thread(CFG, sim.thread_list()[0])
        self.assertFalse(card.terminal)
        self.assertEqual((card.status, card.moves, card.key), ("", [], "MAP-7"))
        self.assertEqual((card.asks[1:], card.no_pending), ([], []))  # only the real prompt of new_card counts
        self.assertTrue(card.confirmed and card.labelled)

    def test_echo_does_not_confirm_or_label_an_open_sequence(self):
        sim = Sim()
        root = sim.root(sweep.first_message(CFG, [1]))
        sim.sev(root, "Label inválida: `Tarefa criada ✅\n• <https://x.example|MAP-9>`. Use uma")
        sim.sev(root, "Label inválida: `<https://x.example|MAP-9> classificada como `security`.`. Use uma")
        card = sweep.parse_thread(CFG, sim.thread_list()[0])
        self.assertFalse(card.confirmed or card.labelled)
        self.assertEqual(card.key, "")

    def test_the_executor_matchers_are_anchored_too(self):
        for text in self.ECHOES:
            self.assertFalse(sweep.sev_asks(text) or sweep.sev_no_pending(text), text)
            self.assertIsNone(sweep.sev_confirmation(text), text)
            self.assertFalse(sweep.sev_labelled_as(text, "security"), text)
        real = "<https://map.example/t/7|MAP-7> classificada como `security`."
        self.assertTrue(sweep.sev_labelled_as(real, "security"))
        self.assertFalse(sweep.sev_labelled_as(real, "bug"))
        self.assertEqual(sweep.sev_confirmation("Tarefa criada ✅\n• <https://m.example/7|MAP-7>\n• Prioridade"), ("MAP-7", "https://m.example/7"))
        self.assertEqual(sweep.sev_confirmation("Esta thread já tem uma tarefa: `MAP-7`"), ("MAP-7", ""))
        self.assertIsNone(sweep.sev_confirmation("Esta thread já tem uma tarefa aguardando prioridade. Responda"))
        self.assertTrue(sweep.sev_asks(f"<@{HOB}> qual a prioridade desta tarefa?\n\nEscolha uma opção:"))
        self.assertTrue(sweep.sev_no_pending(NO_PENDING))


class LostAnswers(unittest.TestCase):
    """The last priority answer or convert gets no confirming reply: the card is retried, then alerted."""

    ERROR = "Desculpe, tive um problema para criar a tarefa no Lerian Map. :error-win:"

    def setUp(self):
        self.sim = Sim(T0 + 600 * MIN)
        self.root = self.sim.root(sweep.first_message(CFG, [1]))
        self.sim.sev(self.root, f"<@{HOB}> qual a prioridade desta tarefa?")
        self.gh = gh_of([pr(1, T0)])

    def plan_types(self):
        return [(a["type"], a.get("key")) for e in self.sim.plan(self.gh) for a in e["actions"]]

    def test_an_error_reply_repeats_the_answer_then_alerts_once(self):
        for attempt in range(3):
            self.sim.hob(self.root, f"<@{SEV}> medium")
            self.sim.sev(self.root, self.ERROR)
            self.sim.clock += 5 * MIN
            self.assertEqual(self.plan_types(), [], attempt)
            self.sim.clock += 6 * MIN
            expected = [("priority_answer", None)] if attempt < 2 else [("alert", "create")]
            self.assertEqual(self.plan_types(), expected, attempt)
        alert = actions(self.sim.plan(self.gh), "alert")[0]
        self.sim.hob(self.root, alert["text"])
        self.sim.clock += HOUR
        self.assertEqual(self.plan_types(), [])

    def test_a_lost_answer_with_no_reply_at_all_is_repeated(self):
        self.sim.hob(self.root, f"<@{SEV}> medium")
        self.sim.clock += 5 * MIN
        self.assertEqual(self.plan_types(), [])
        self.sim.clock += 6 * MIN
        self.assertEqual(self.plan_types(), [("priority_answer", None)])

    def test_an_unanswered_convert_is_repeated_as_a_convert(self):
        self.sim.hob(self.root, f"<@{SEV}> medium")
        self.sim.sev(self.root, NO_PENDING)
        self.sim.hob(self.root, f"<@{SEV}> convert to task medium")
        self.sim.clock += 11 * MIN
        self.assertEqual(self.plan_types(), [("convert", None)])

    def test_an_error_reply_without_any_prompt_alerts_after_the_busy_window(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.root(sweep.first_message(CFG, [1]))
        sim.sev(root, "Este canal ainda não está mapeado. :error-win:")
        sim.clock += 30 * MIN
        self.assertEqual(sim.plan(self.gh), [])
        sim.clock += 3 * HOUR
        self.assertEqual([(a["type"], a["key"]) for e in sim.plan(self.gh) for a in e["actions"]], [("alert", "create")])

    def test_a_stuck_card_keeps_new_prs_waiting_without_a_second_card(self):
        self.sim.hob(self.root, f"<@{SEV}> medium")
        self.sim.sev(self.root, self.ERROR)
        self.sim.clock += 5 * MIN
        gh = gh_of([pr(1, T0), pr(150, self.sim.clock - 90 * MIN)])
        self.assertNotIn("open_card", types(self.sim.plan(gh)))


class LabelRetries(unittest.TestCase):
    def test_three_label_commands_without_confirmation_then_one_alert(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([1], labelled=False)
        for _ in range(3):
            sim.hob(root, f"<@{SEV}> label security")
        sim.clock += HOUR
        plans = sim.plan(gh_of([pr(1, T0)]))
        self.assertEqual([(a["type"], a["key"]) for e in plans for a in e["actions"]], [("alert", "label")])
        sim.hob(root, plans[0]["actions"][0]["text"])
        sim.clock += HOUR
        self.assertEqual(sim.plan(gh_of([pr(1, T0)])), [])

    def test_a_label_is_not_repeated_inside_the_gap(self):
        # Mutant label_recent: `if False:` in place of the resend-gap check.
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([1], labelled=False)
        sim.hob(root, f"<@{SEV}> label security")
        sim.clock += 3 * MIN
        self.assertEqual(sim.plan(gh_of([pr(1, T0)])), [])

    def test_a_label_is_repeated_after_the_gap_below_the_cap(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([1], labelled=False)
        sim.hob(root, f"<@{SEV}> label security")
        sim.clock += 11 * MIN
        self.assertEqual(types(sim.plan(gh_of([pr(1, T0)]))), ["label"])


class EndAndOtherCards(unittest.TestCase):
    def test_open_prs_of_another_live_card_do_not_block_the_end(self):
        sim = Sim(T0 + 600 * MIN)
        sim.legacy_card(5)
        root = sim.new_card([1, 2])
        sim.tag(root, [1, 2])
        sim.clock += HOUR
        gh = gh_of([pr(5, T0)], {1: merged(sim.clock - 40 * MIN), 2: closed(sim.clock - 40 * MIN)})
        plans = sim.plan(gh)
        end = actions(plans, "end")[0]
        self.assertEqual((end["command"], end["placed_elsewhere"]), ("done", [5]))
        self.assertTrue(sweep.end_still_valid(end, [5]))
        self.assertFalse(sweep.end_still_valid(end, [5, 77]))  # a new PR still blocks it
        self.assertFalse(sweep.end_still_valid(end, [1]))
        done = sim.sweep(gh)
        self.assertEqual([k for k, _ in done if k in ("update", "end")], ["update", "end"])
        self.assertTrue(any(sweep.END_DONE in m["text"] for m in sim.threads[root]["replies"]))

    def test_the_end_still_waits_for_an_unplaced_pr(self):
        sim = Sim(T0 + 600 * MIN)
        sim.legacy_card(5)
        root = sim.new_card([1])
        sim.tag(root, [1])
        sim.clock += HOUR
        gh = gh_of([pr(5, T0), pr(9, sim.clock - 1 * MIN)], {1: merged(sim.clock - 40 * MIN)})
        self.assertNotIn("end", types(sim.plan(gh)))


class ReadoptEdges(unittest.TestCase):
    def test_a_card_with_only_readopted_prs_does_not_open(self):
        sim = Sim(T0 + 600 * MIN)
        old = sim.new_card([128])
        sim.tag(old, [128])
        sim.react(old, "done-2")  # a person ended it with #128 open
        sim.clock += 3 * HOUR
        gh = gh_of([pr(128, T0)])
        self.assertEqual(sim.plan(gh), [])
        gh = gh_of([pr(128, T0), pr(200, sim.clock - 90 * MIN)])
        plans = sim.plan(gh)
        self.assertEqual(actions(plans, "open_card")[0]["prs"], [128, 200])

    def test_a_stale_end_line_does_not_hide_a_person_ended_card(self):
        sim = Sim(T0 + 600 * MIN)
        old = sim.new_card([1])
        sim.hob(old, f"{sweep.line_closed(CFG, 1)}\n{sweep.END_DELETE}")
        sim.hob(old, f"<@{SEV}> delete")
        sim.sev(old, "Não é possível fechar a task sem um responsável. :error-win:")
        sim.hob(old, sweep.line_joined(CFG, 150, "medium"))  # a join after the refused end
        sim.tag(old, [150], "later")
        sim.react(old, "done-2")  # a person ended it with #150 open
        sim.clock += 3 * HOUR
        gh = gh_of([pr(150, T0), pr(200, sim.clock - 90 * MIN)])
        done = sim.sweep(gh)
        update = [a for k, a in done if k == "update"][0]
        self.assertTrue(any("não volta para a análise automática" in line for line in update["lines"]))
        self.assertEqual([a["prs"] for k, a in done if k == "tag"], [[200]])

    def test_the_history_keeps_reading_until_the_two_newest_cards(self):
        w = World()
        sim = w.sim
        sim.clock = T0
        c1 = sim.root(sweep.first_message(CFG, [100]))
        for day in range(1, 11):
            sim.clock = T0 + day * 86400
            for _ in range(3):
                sim.root("chatter", user=PERSON)
        sim.clock = T0 + 11 * 86400
        c2 = sim.root(sweep.first_message(CFG, [139]))
        now = T0 + 12 * 86400
        cfg = dict(CFG, channel_id=CHANNEL_ID, slack_token=SLACK_TOKEN, history_days=90)
        with w.patches():
            roots = sweep.read_history(cfg, T0 + 9 * 86400, now)
        self.assertEqual([m["ts"] for m in roots], [c2, c1])

    def test_the_history_stops_after_the_two_newest_cards_past_the_window(self):
        w = World()
        sim = w.sim
        for day in range(0, 30):
            sim.clock = T0 + day * 86400
            sim.root("chatter", user=PERSON)
            sim.root("chatter", user=PERSON)
        sim.clock = T0 + 30 * 86400
        sim.root(sweep.first_message(CFG, [100]))
        sim.clock += 60
        sim.root(sweep.first_message(CFG, [139]))
        cfg = dict(CFG, channel_id=CHANNEL_ID, slack_token=SLACK_TOKEN, history_days=90)
        with w.patches():
            roots = sweep.read_history(cfg, T0 + 29 * 86400 + 1, T0 + 31 * 86400)
        self.assertEqual(len(roots), 2)
        self.assertLessEqual(w.slack_methods.count("conversations.history"), 3)  # 2 cards + a little past the window
        # With a single card the stop rule never fires: it reads on to the end of the window.
        w2 = World()
        w2.sim.clock = T0
        for _ in range(7):
            w2.sim.root("chatter", user=PERSON)
        w2.sim.root(sweep.first_message(CFG, [1]))
        with w2.patches():
            sweep.read_history(cfg, T0 - 1, T0 + 100)
        self.assertEqual(w2.slack_methods.count("conversations.history"), 4)

    def test_a_live_card_older_than_history_days_is_found(self):
        w = World()
        sim = w.sim
        sim.clock = T0
        card = sim.new_card([100])
        sim.clock = T0 + 100 * 86400
        for _ in range(5):
            sim.root("chatter", user=PERSON)
        cfg = dict(CFG, channel_id=CHANNEL_ID, slack_token=SLACK_TOKEN, history_days=90)
        with w.patches():
            roots = sweep.read_history(cfg, T0 + 99 * 86400, T0 + 101 * 86400)
        self.assertEqual([m["ts"] for m in roots], [card])

    def test_past_the_window_only_new_format_roots_are_kept(self):
        w = World()
        sim = w.sim
        sim.clock = T0
        sim.legacy_card(5)
        new = sim.root(sweep.first_message(CFG, [6]))
        sim.clock = T0 + 100 * 86400
        recent = sim.legacy_card(7)
        cfg = dict(CFG, channel_id=CHANNEL_ID, slack_token=SLACK_TOKEN, history_days=90)
        with w.patches():
            roots = sweep.read_history(cfg, T0 + 99 * 86400, T0 + 101 * 86400)
        self.assertEqual([m["ts"] for m in roots], [recent, new])

    def test_past_the_window_an_old_legacy_root_is_dropped_when_no_new_root_ends_the_scan(self):
        w = World()
        sim = w.sim
        sim.clock = T0
        sim.legacy_card(5)
        sim.clock = T0 + 100 * 86400
        recent = sim.legacy_card(7)
        cfg = dict(CFG, channel_id=CHANNEL_ID, slack_token=SLACK_TOKEN, history_days=90)
        with w.patches():
            roots = sweep.read_history(cfg, T0 + 99 * 86400, T0 + 101 * 86400)
        self.assertEqual([m["ts"] for m in roots], [recent])

    def test_two_new_roots_newer_than_stop_before_do_not_hide_a_legacy_root_inside_the_window(self):
        w = World()
        sim = w.sim
        sim.clock = T0
        legacy = sim.legacy_card(5)
        sim.clock = T0 + 86400
        c1 = sim.root(sweep.first_message(CFG, [6]))
        c2 = sim.root(sweep.first_message(CFG, [7]))
        cfg = dict(CFG, channel_id=CHANNEL_ID, slack_token=SLACK_TOKEN, history_days=90)
        with w.patches():
            roots = sweep.read_history(cfg, T0 - 86400, T0 + 2 * 86400)
        self.assertEqual({m["ts"] for m in roots}, {c1, c2, legacy})

    def test_the_page_cap_without_any_card_warns(self):
        w = World()
        for _ in range(6):
            w.sim.root("chatter", user=PERSON)
        cfg = dict(CFG, channel_id=CHANNEL_ID, slack_token=SLACK_TOKEN, history_days=90)
        buffer = io.StringIO()
        with w.patches(), mock.patch.object(sweep, "HISTORY_PAGES", 2), contextlib.redirect_stdout(buffer):
            roots = sweep.read_history(cfg, 0, w.sim.clock)
        self.assertEqual(roots, [])
        self.assertIn("No repository card was found", buffer.getvalue())

    def test_card_threads_are_read_with_a_cursor(self):
        pages = {
            "": {"ok": True, "messages": [{"ts": "1.000000"}, {"ts": "2.000000"}], "response_metadata": {"next_cursor": "c1"}},
            "c1": {"ok": True, "messages": [{"ts": "3.000000"}], "response_metadata": {"next_cursor": "c2"}},
            "c2": {"ok": True, "messages": [{"ts": "4.000000"}]},
        }
        seen = []

        def fake(method, token, params):
            seen.append(params.get("cursor", ""))
            return pages[params.get("cursor", "")]

        cfg = {"channel_id": CHANNEL_ID, "slack_token": SLACK_TOKEN}
        with mock.patch.multiple(sweep, http_post=fake):
            replies = sweep.read_replies(cfg, "1.000000")
        self.assertEqual([m["ts"] for m in replies], ["2.000000", "3.000000", "4.000000"])
        self.assertEqual(seen, ["", "c1", "c2"])


class CollectWorld(unittest.TestCase):
    def test_a_live_card_older_than_history_days_gets_no_second_card(self):
        w = World()
        sim = w.sim
        sim.clock = T0
        root = sim.new_card([100])
        sim.tag(root, [100])
        sim.hob(root, sweep.line_joined(CFG, 120, "medium"))
        sim.tag(root, [120], "later")
        sim.clock = T0 + 200 * 86400
        w.add_open(120, age_min=160 * 24 * 60)
        w.pulls[100] = gh_pr(100, T0, state="closed", merged_at=T0 + 86400, closed_at=T0 + 86400)
        code, outputs, log = w.run(DRY_RUN="true")
        self.assertEqual(code, 0)
        self.assertNotIn("open_card", log)

    def test_first_run_without_any_card_opens_one(self):
        w = World()
        w.add_open(1)
        code, outputs, log = w.run(DRY_RUN="true")
        self.assertEqual(code, 0)
        self.assertIn("open_card", log)

    def test_a_closed_member_reopened_and_merged_between_sweeps_is_seen(self):
        w = World()
        sim = w.sim
        root = sim.new_card([1, 2])
        sim.tag(root, [1, 2])
        sim.hob(root, sweep.line_closed(CFG, 2))
        w.add_open(1)
        w.pulls[2] = gh_pr(2, T0, state="closed", merged_at=sim.clock - 5 * MIN, closed_at=sim.clock - 5 * MIN)
        w.run()
        self.assertIn(f"/repos/{REPO}/pulls/2", w.gh_paths)
        self.assertIn(f"{link(2)} mergeado.", [text for _, text in w.posts])
        self.assertFalse([p for p in w.gh_paths if "/issues/2/" in p])  # a recorded close reads pulls/N only


class SeverinoSteps(unittest.TestCase):
    """What the executor does when Severino does not follow the usual script."""

    def test_nenhuma_tarefa_pendente_stops_before_the_label_and_the_next_run_converts(self):
        w = World()
        w.add_open(1)
        w.severino = "no_pending"
        code, outputs, _ = w.run()
        texts = [t for _, t in w.posts]
        self.assertEqual(texts, [sweep.first_message(CFG, [1]), f"<@{SEV}> medium"])
        self.assertEqual((code, outputs["cards-failed"]), (1, "1"))
        w.sim.clock += 11 * MIN
        w.open = [gh_pr(1, w.sim.clock - 100 * MIN)]
        w.severino = "auto"
        code, _, _ = w.run()
        self.assertEqual([t for _, t in w.posts][2], f"<@{SEV}> convert to task medium")
        self.assertEqual(code, 0)

    def test_a_silent_label_is_a_bounded_wait_without_a_tag(self):
        w = World()
        w.add_open(1)
        w.severino = "no_label"
        start = w.sim.clock
        code, outputs, log = w.run()
        texts = [t for _, t in w.posts]
        self.assertEqual(texts, [sweep.first_message(CFG, [1]), f"<@{SEV}> medium", f"<@{SEV}> label security"])
        self.assertEqual((code, outputs["cards-failed"]), (1, "1"))
        self.assertIn("Timed out", log)
        self.assertLessEqual(w.sim.clock - start, 2 * sweep.WAIT_SECONDS + 4 * sweep.POLL_SECONDS + 20)

    def test_a_thread_that_already_has_a_task_continues_to_the_label(self):
        # Severino made the task and mapped the thread but lost "Tarefa criada": a priority word gets the help text,
        # which leads to the convert ("Esta thread já tem uma tarefa"), then the label and the first tag.
        w = World()
        root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        w.sim.hob(root, f"<@{SEV}> medium")
        w.sim.clock += 11 * MIN
        w.add_open(1, age_min=300)
        w.severino = "has_task"
        code, outputs, _ = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(texts[:3], [f"<@{SEV}> medium", f"<@{SEV}> convert to task medium", f"<@{SEV}> label security"])
        self.assertTrue(texts[3].startswith(f"<@{AGENT}> faça a triagem destes PRs"))
        self.assertEqual((code, outputs["cards-failed"]), (0, "0"))

    def test_a_help_severino_gives_a_person_during_a_convert_does_not_end_the_wait(self):
        # The convert step accepts "aguardando prioridade", not a help: the person's help lands before "Tarefa criada".
        w = World()
        root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        w.sim.hob(root, f"<@{SEV}> medium")
        w.sim.sev(root, SEV_HELP_TEXT)  # the help that proves the task: the plan is a convert
        w.sim.clock += 11 * MIN
        w.add_open(1, age_min=300)
        w.severino = "person_help"
        code, outputs, log = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(texts[:3], [f"<@{SEV}> convert to task medium", f"<@{SEV}> label security", texts[2]])
        self.assertTrue(texts[2].startswith(f"<@{AGENT}> faça a triagem destes PRs"))
        self.assertNotIn("did not take the answer", log)
        self.assertEqual((code, outputs["cards-failed"]), (0, "0"))


class ResumeInOneSweep(unittest.TestCase):
    def test_a_card_severino_lost_is_recovered_up_to_the_first_tag_in_one_sweep(self):
        w = World()
        w.add_open(1)
        w.severino = "no_pending"
        code, outputs, _ = w.run()
        self.assertEqual((code, len(w.posts)), (1, 2))
        w.sim.clock += 11 * MIN
        w.open = [gh_pr(1, w.sim.clock - 100 * MIN)]
        w.severino = "auto"
        code, outputs, _ = w.run()
        texts = [t for _, t in w.posts][2:]
        self.assertEqual(texts[0], f"<@{SEV}> convert to task medium")
        self.assertEqual(texts[1], f"<@{SEV}> label security")
        self.assertTrue(texts[2].startswith(f"<@{AGENT}> faça a triagem destes PRs"))
        self.assertEqual((code, outputs["cards-failed"], outputs["cards-opened"], len(texts)), (0, "0", "0", 3))

    def test_a_card_waiting_only_for_its_label_gets_label_and_tag_in_one_sweep(self):
        w = World()
        root = w.sim.new_card([1], labelled=False)
        w.add_open(1, age_min=300)
        w.sim.clock += 11 * MIN
        w.open = [gh_pr(1, w.sim.clock - 300 * MIN)]
        w.severino = "has_task"
        code, outputs, _ = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(texts[0], f"<@{SEV}> label security")
        self.assertTrue(texts[1].startswith(f"<@{AGENT}> faça a triagem destes PRs"))
        self.assertEqual((code, len(texts)), (0, 2))


class WaitAuthor(unittest.TestCase):
    """The live waits accept Severino's replies only; the same text from a person changes nothing."""

    def test_a_lookalike_confirmation_from_a_person_is_not_a_task(self):
        w = World()
        w.add_open(1)
        w.severino = "impostor"
        code, outputs, log = w.run()
        self.assertEqual([t for _, t in w.posts], [sweep.first_message(CFG, [1]), f"<@{SEV}> medium"])
        self.assertIn("Timed out", log)
        self.assertEqual((code, outputs["cards-failed"]), (1, "1"))

    def test_a_lookalike_label_answer_from_a_person_is_not_a_label(self):
        w = World()
        w.add_open(1)
        w.severino = "impostor_label"
        code, outputs, log = w.run()
        texts = [t for _, t in w.posts]
        self.assertEqual(texts, [sweep.first_message(CFG, [1]), f"<@{SEV}> medium", f"<@{SEV}> label security"])
        self.assertIn("Timed out", log)
        self.assertEqual((code, outputs["cards-failed"]), (1, "1"))


class PostGap(unittest.TestCase):
    def test_consecutive_posts_without_a_severino_reply_are_spaced(self):
        w = World()
        w.severino = "silent"
        cfg = sweep.read_config(ENV) | {"channel_id": CHANNEL_ID, "agent": AGENT}
        with w.patches():
            runner = sweep.Runner(cfg)
            root = runner.post(sweep.first_message(CFG, [1]))
            runner.post(f"<@{AGENT}> um", root)
            runner.post(f"<@{AGENT}> dois", root)
        gaps = [b - a for a, b in zip(w.post_times, w.post_times[1:])]
        self.assertTrue(all(g >= sweep.POST_GAP_SECONDS for g in gaps), gaps)


class FreshReads(unittest.TestCase):
    def build(self, legacy=3):
        w = World()
        for n in range(1, legacy + 1):
            w.sim.legacy_card(n, key=f"MAP-{n}")
            w.pulls[n] = gh_pr(n, T0, state="closed", merged_at=w.sim.clock - 5 * HOUR, closed_at=w.sim.clock - 5 * HOUR)
        w.closed = [w.pulls[n] for n in range(1, legacy + 1)]
        w.add_open(20, age_min=30)
        w.add_open(21, age_min=30)
        return w

    def test_each_entry_reads_only_its_own_thread(self):
        w = self.build()
        code, outputs, _ = w.run()
        self.assertEqual((code, outputs["cards-failed"]), (0, "0"))
        done = [t for _, t in w.posts if t == f"<@{SEV}> done"]
        self.assertEqual(len(done), 3)
        # One history scan (3 legacy roots, 2 per page), one thread read per card at the snapshot, one more for each
        # of the two cards that follow the first and one for the card that opens, and never the history again.
        self.assertLessEqual(w.slack_methods.count("conversations.history"), 2)
        self.assertEqual(w.slack_methods.count("conversations.replies") - w.waits, 3 + 2 + 1)
        # The two open PRs: one commit read each, in the snapshot only.
        self.assertEqual(sum("/commits/" in p for p in w.gh_paths), 2)
        # The open list: the snapshot (2 pages) plus the pre-end read of each of the 3 ends (2 pages).
        self.assertEqual(w.open_reads, 2 + 3 * 2)

    def test_a_card_ended_by_a_person_after_the_snapshot_is_left_alone(self):
        w = self.build(legacy=2)
        roots = list(w.sim.threads)
        w.on_open_read = lambda n: w.sim.react(roots[1], "done-2") if n == 3 else None
        code, outputs, log = w.run()
        self.assertEqual([th for th, _ in w.posts if th == roots[1]], [])
        self.assertIn("nothing left to do", log)

    def test_the_commit_priorities_are_cached_by_head_sha(self):
        w = World()
        w.add_open(1)
        cfg = sweep.read_config(ENV)
        with w.patches():
            sweep.collect_github(cfg, w.sim.clock)
            sweep.collect_github(cfg, w.sim.clock)
        self.assertEqual(sum("/commits/" in p for p in w.gh_paths), 1)


class OtherCardsStayOut(unittest.TestCase):
    def test_a_legacy_end_never_lands_in_the_new_cards_thread(self):
        w = World()
        legacy = w.sim.legacy_card(5)
        w.pulls[5] = gh_pr(5, T0, state="closed", merged_at=w.sim.clock - 5 * HOUR, closed_at=w.sim.clock - 5 * HOUR)
        w.closed = [w.pulls[5]]
        w.add_open(6, age_min=90)
        code, outputs, _ = w.run()
        self.assertEqual((code, outputs["cards-opened"]), (0, "1"))
        legacy_posts = [t for th, t in w.posts if th == legacy]
        self.assertEqual(legacy_posts, [sweep.line_merged(CFG, 5) + "\n" + sweep.END_DONE, f"<@{SEV}> done"])
        new_root = next(th for th in w.sim.threads if th != legacy)
        new_posts = [t for th, t in w.posts if th == new_root]
        self.assertTrue(new_posts)
        for text in new_posts:
            self.assertNotIn(sweep.line_merged(CFG, 5), text)
            self.assertNotIn(sweep.END_DONE, text)
            self.assertNotIn(f"<@{SEV}> done", text)
            self.assertNotIn(f"<@{SEV}> delete", text)


class Config(unittest.TestCase):
    def test_good_config_and_defaults(self):
        cfg = sweep.read_config(ENV)
        self.assertEqual((cfg["batch_max"], cfg["quiet_minutes"], cfg["busy_hours"]), (5, 20, 2))
        self.assertFalse(cfg["dry_run"])
        self.assertEqual(cfg["repo"], REPO)

    def test_a_zero_quiet_window_is_accepted(self):
        self.assertEqual(sweep.read_config(dict(ENV, QUIET_MINUTES="0"))["quiet_minutes"], 0)

    def test_invalid_values_fail(self):
        for name, value in (
            ("CHANNEL", "devops"), ("CHANNEL", ""), ("AGENT", ""), ("AGENT", "noro"), ("REVIEWER", "sarah"),
            ("ALERT", "<!subteam^S0DEVOPS>"), ("ALERT", "devops"), ("ALERT", "@"), ("ALERT", "@dev ops"),
            ("SEVERINO", "x"), ("BATCH_MAX", "0"), ("BATCH_MAX", "21"),
            ("BATCH_MAX", "5; rm"), ("QUIET_MINUTES", "-1"), ("HISTORY_DAYS", "400"), ("DRY_RUN", "yes"),
            ("SLACK_TOKEN", ""), ("GH_TOKEN", ""), ("GITHUB_REPOSITORY", "no-slash"), ("CLASSIFICATION", "Sec rity"),
            ("VERSION_UPDATES_BRANCH", "a b"),
        ):
            with self.assertRaises(sweep.SweepError, msg=(name, value)):
                sweep.read_config(dict(ENV, **{name: value}))

    def test_names_are_accepted_and_resolved(self):
        cfg = sweep.read_config(dict(ENV, AGENT="@noro", DRY_RUN="TRUE"))
        self.assertTrue(cfg["dry_run"])
        with mock.patch.object(sweep, "http_post", lambda m, t, p: {"ok": True, "members": [
            {"id": "U0GONE", "name": "noro", "deleted": True},
            {"id": "U0NORO", "name": "noro"}]}):
            cfg["slack_token"] = "x"
            self.assertEqual(sweep.resolve_user(cfg, "@noro", "agent"), "U0NORO")
            self.assertEqual(sweep.resolve_user(cfg, "U0X", "agent"), "U0X")

    def test_a_name_resolves_only_by_exact_handle(self):
        cfg = sweep.read_config(dict(ENV, AGENT="@sarah"))
        cfg["slack_token"] = "x"
        members = [
            {"id": "U0HUMAN", "name": "joe", "real_name": "sarah", "profile": {"display_name": "sarah"}},
            {"id": "U0BOT", "name": "sarah-lerian", "profile": {"display_name": "Sarah"}},
        ]
        with mock.patch.object(sweep, "http_post", lambda m, t, p: {"ok": True, "members": members}):
            with self.assertRaises(sweep.SweepError):
                sweep.resolve_user(cfg, "@sarah", "reviewer")
            self.assertEqual(sweep.resolve_user(cfg, "@Sarah-Lerian", "reviewer"), "U0BOT")

    def test_alert_takes_a_group_id_or_a_handle(self):
        self.assertEqual(sweep.read_config(dict(ENV, ALERT="@devops"))["alert_input"], "@devops")
        self.assertEqual(sweep.read_config(dict(ENV, ALERT="S0DEVOPS"))["alert_input"], "S0DEVOPS")
        self.assertEqual(sweep.read_config(dict(ENV, ALERT=""))["alert_input"], "")
        with self.assertRaisesRegex(sweep.SweepError, r"@handle"):
            sweep.read_config(dict(ENV, ALERT="devops"))


class ResolveGroup(unittest.TestCase):
    GROUPS = [
        {"id": "S0OTHER", "handle": "ops", "name": "devops", "description": "@devops"},
        {"id": "S0SRE", "handle": "devops-sre", "name": "DevOps SRE"},
        {"id": "S0DEVOPS", "handle": "devops", "name": "DevOps", "date_delete": 0},
    ]

    def resolve(self, value, answer=None):
        cfg = {"slack_token": "x"}
        calls = []

        def post(method, token, params):
            calls.append(method)
            return answer or {"ok": True, "usergroups": self.GROUPS}

        with mock.patch.object(sweep, "http_post", post):
            try:
                return sweep.resolve_group(cfg, value), calls
            except sweep.SweepError as exc:
                return exc, calls

    def test_an_id_and_empty_pass_through_without_a_call(self):
        self.assertEqual(self.resolve("S0DEVOPS"), ("S0DEVOPS", []))
        self.assertEqual(self.resolve(""), ("", []))

    def test_a_handle_resolves_by_exact_handle_ignoring_case(self):
        self.assertEqual(self.resolve("@devops"), ("S0DEVOPS", ["usergroups.list"]))
        self.assertEqual(self.resolve("@DevOps"), ("S0DEVOPS", ["usergroups.list"]))
        result, _ = self.resolve("@dev")
        self.assertIsInstance(result, sweep.SweepError)
        self.assertIn("unknown", str(result))

    def test_a_mixed_case_slack_handle_still_matches(self):
        groups = [{"id": "S0DEVOPS", "handle": "DevOps"}]
        self.assertEqual(self.resolve("@devops", {"ok": True, "usergroups": groups})[0], "S0DEVOPS")

    def test_name_and_description_never_match(self):
        groups = [{"id": "S0OTHER", "handle": "ops", "name": "devops", "description": "devops"}]
        result, _ = self.resolve("@devops", {"ok": True, "usergroups": groups})
        self.assertIsInstance(result, sweep.SweepError)
        self.assertIn("unknown", str(result))

    def test_a_disabled_group_is_skipped(self):
        groups = [
            {"id": "S0OLD", "handle": "devops", "date_delete": 1700000000},
            {"id": "S0DEVOPS", "handle": "devops", "date_delete": 0},
        ]
        self.assertEqual(self.resolve("@devops", {"ok": True, "usergroups": groups})[0], "S0DEVOPS")

    def test_unknown_handle_and_missing_scope_raise(self):
        result, _ = self.resolve("@nobody")
        self.assertIsInstance(result, sweep.SweepError)
        self.assertIn("S...", str(result))
        result, _ = self.resolve("@devops", {"ok": False, "error": "missing_scope"})
        self.assertIsInstance(result, sweep.SweepError)
        self.assertIn("usergroups:read", str(result))

    def test_any_other_slack_refusal_stays_a_sweep_error(self):
        result, calls = self.resolve("@devops", {"ok": False, "error": "plan_upgrade_required"})
        self.assertIsInstance(result, sweep.SweepError)
        self.assertIn("plan_upgrade_required", str(result))
        self.assertNotIn("usergroups:read", str(result))
        self.assertEqual(calls, ["usergroups.list"])

    def test_a_matched_id_that_is_not_a_group_id_raises(self):
        groups = [{"id": "S0A> <!channel", "handle": "devops"}]
        result, _ = self.resolve("@devops", {"ok": True, "usergroups": groups})
        self.assertIsInstance(result, sweep.SweepError)
        self.assertNotIn("channel", str(result))


class AlertHandle(unittest.TestCase):
    def alert_texts(self, w):
        w.add_open(1)
        w.severino = "impostor"
        for _ in range(4):
            w.run(**w.env)
            w.sim.clock += 3 * HOUR
            w.open = [gh_pr(1, w.sim.clock - 400 * MIN)]
        return [t for _, t in w.posts if "<!subteam^" in t]

    def test_a_handle_alert_carries_the_resolved_id_and_is_safe_to_post(self):
        w = World()
        w.env = {"ALERT": "@devops"}
        texts = self.alert_texts(w)
        self.assertTrue(texts)
        allowed = {f"<@{SEV}>", f"<@{AGENT}>", "<!subteam^S0DEVOPS>"}
        for text in texts:
            self.assertIn("<!subteam^S0DEVOPS>", text)
            self.assertTrue(sweep.is_severino_safe(text, allowed), text)
        self.assertEqual(w.slack_methods.count("usergroups.list"), 4)

    def test_an_id_alert_never_lists_user_groups(self):
        w = World()
        w.env = {}
        self.assertTrue(self.alert_texts(w))
        self.assertNotIn("usergroups.list", w.slack_methods)


class TransportErrors(unittest.TestCase):
    ERRORS = (
        http.client.RemoteDisconnected("SECRET-body"), ConnectionResetError("SECRET-body"),
        ssl.SSLError("SECRET-body"), http.client.IncompleteRead(b"SECRET-body"), OSError("SECRET-body"),
    )

    def test_http_post_turns_every_transport_error_into_a_bounded_answer(self):
        for exc in self.ERRORS:
            with mock.patch.object(sweep.urllib.request, "urlopen", side_effect=exc):
                answer = sweep.http_post("auth.test", "tok-SECRET", {})
            self.assertFalse(answer["ok"], exc)
            self.assertNotIn("SECRET", answer["error"])

    def test_gh_get_turns_every_transport_error_into_a_content_free_sweep_error(self):
        for exc in self.ERRORS:
            with mock.patch.object(sweep.urllib.request, "urlopen", side_effect=exc):
                with self.assertRaises(sweep.SweepError) as ctx:
                    sweep.gh_get("tok-SECRET", "/repos/o/r/pulls")
            self.assertNotIn("SECRET", str(ctx.exception))


class FloodedLists(unittest.TestCase):
    """Anyone can comment on a closed public PR: an overflowing comment or event list never stops the sweep."""

    def card(self, closed_line):
        w = World()
        sim = w.sim
        root = sim.new_card([1, 2])
        sim.tag(root, [1, 2])
        if closed_line:
            sim.hob(root, sweep.line_closed(CFG, 2))
        w.add_open(1)
        w.pulls[2] = gh_pr(2, T0, state="closed", closed_at=sim.clock - 5 * MIN)
        w.comments[2] = [{"user": HUMAN, "body": f"c{i}"} for i in range(20)]  # 10 pages of 2 against a cap of 3
        return w

    def go(self, w):
        with mock.patch.object(sweep, "GH_MAX_PAGES", 3):
            return w.run()

    def test_a_recorded_closed_member_reads_only_its_pull_request(self):
        w = self.card(closed_line=True)
        code, _, _ = self.go(w)
        self.assertEqual(code, 0)
        self.assertFalse([p for p in w.gh_paths if "/issues/2/" in p])

    def test_a_member_that_closes_with_a_flooded_comment_list_gets_a_plain_close_line(self):
        w = self.card(closed_line=False)
        code, _, log = self.go(w)
        self.assertEqual(code, 0)
        self.assertIn(sweep.line_closed(CFG, 2), "\n".join(t for _, t in w.posts))
        self.assertIn("::warning::PR #2:", log)
        self.assertNotIn("c1", log)

    def test_a_flooded_event_list_is_tolerated_too(self):
        w = self.card(closed_line=False)
        w.comments[2] = []
        w.events[2] = [{"event": "labeled", "actor": HUMAN} for _ in range(20)]
        code, _, log = self.go(w)
        self.assertEqual(code, 0)
        self.assertIn(sweep.line_closed(CFG, 2), "\n".join(t for _, t in w.posts))

    def test_a_flooded_closed_list_still_lets_a_live_card_be_planned(self):
        w = self.card(closed_line=False)
        w.comments[2] = []
        for n in range(100, 107):  # people's closed PRs, updated just now: more than the 3 pages of 2
            w.closed.append(gh_pr(n, w.sim.clock - 3 * HOUR, user=HUMAN, state="closed", updated=w.sim.clock - 10 * MIN))
        w.closed.append(gh_pr(2, T0, state="closed", closed_at=w.sim.clock - 5 * MIN, updated=w.sim.clock - 5 * MIN))
        code, _, log = self.go(w)
        self.assertEqual(code, 0)
        self.assertIn(sweep.line_closed(CFG, 2), "\n".join(t for _, t in w.posts))
        self.assertIn("::warning::The closed pull request list", log)

    def flood_closed(self, w, count=7):
        """People's closed PRs, updated after the card's members: more than the 3 pages of 2 the cap reads."""
        for n in range(100, 100 + count):
            w.closed.append(gh_pr(n, w.sim.clock - 3 * HOUR, user=HUMAN, state="closed", updated=w.sim.clock - 10 * MIN))

    def test_a_flood_with_no_open_pr_still_ends_the_live_card(self):
        # Mutants: early_exit (the closed_truncated bypass dropped) and window_start (the starts.append dropped).
        w = World()
        sim = w.sim
        now = sim.clock
        sim.clock = now - 4 * HOUR
        root = sim.new_card([1, 2])
        sim.tag(root, [1, 2])
        sim.clock = now - 3 * HOUR  # #1's line is older than the quiet window, so the card may end in this sweep
        sim.hob(root, sweep.line_merged(CFG, 1))
        sim.clock = now
        w.pulls[1] = gh_pr(1, T0, state="closed", merged_at=now - 3 * HOUR, closed_at=now - 3 * HOUR)
        w.pulls[2] = gh_pr(2, T0, state="closed", merged_at=now - 30 * MIN, closed_at=now - 30 * MIN)
        self.flood_closed(w)
        w.closed.append(gh_pr(2, T0, state="closed", merged_at=now - 30 * MIN, closed_at=now - 30 * MIN,
                              updated=now - 30 * MIN))  # older than the flood: past the cap
        code, _, log = self.go(w)
        self.assertEqual(code, 0)
        texts = [t for _, t in w.posts]
        self.assertTrue(any(t.startswith(f"{link(2)} mergeado.") for t in texts))
        self.assertTrue(any(t.endswith(sweep.END_DONE) for t in texts))
        self.assertIn(f"<@{SEV}> done", texts)
        self.assertIn("::warning::The closed pull request list", log)

    def test_a_flood_reads_the_whole_history_window_for_an_old_legacy_card(self):
        # Mutant window_stop: without the history-window entry in `starts`, the read stops at the newest open PR.
        w = World()
        sim = w.sim
        now = sim.clock
        sim.clock = now - 10 * 86400
        sim.legacy_card(5)
        sim.clock = now - 5 * 86400
        ended = sim.new_card([40])
        sim.react(ended, "done-2")
        sim.clock = now - 2 * 86400
        live = sim.new_card([50])
        sim.tag(live, [50])
        sim.clock = now
        w.open.append(gh_pr(50, now - 2 * 86400))
        w.pulls[5] = gh_pr(5, T0, state="closed", merged_at=now - 30 * MIN, closed_at=now - 30 * MIN)
        self.flood_closed(w)
        code, _, log = self.go(w)
        self.assertEqual(code, 0)
        self.assertTrue(any(t.startswith(f"{link(5)} mergeado.") for _, t in w.posts))
        self.assertIn("::warning::The closed pull request list", log)

    def flooded_thread(self, w, root):
        for i in range(20):  # 10 pages of 2 against a cap of 3
            w.sim.reply(root, PERSON, f"c{i}")
        w.reply_page = 2

    def thread_world(self):
        w = World()
        sim = w.sim
        sim.legacy_card(5)
        w.pulls[5] = gh_pr(5, T0, state="closed", merged_at=sim.clock - 30 * MIN, closed_at=sim.clock - 30 * MIN)
        w.closed.append(gh_pr(5, T0, state="closed", merged_at=sim.clock - 30 * MIN, closed_at=sim.clock - 30 * MIN,
                              updated=sim.clock - 30 * MIN))
        return w

    def test_a_flooded_live_card_thread_fails_that_card_only(self):
        # Mutant thread_reraise: `except ListTooLong` re-raising stops the whole collect phase.
        w = self.thread_world()
        root = w.sim.new_card([1])
        self.flooded_thread(w, root)
        w.sim.clock += HOUR
        w.add_open(1, age_min=300)
        with mock.patch.object(sweep, "HISTORY_PAGES", 3):
            code, outputs, log = w.run()
        self.assertEqual((code, outputs["cards-failed"]), (1, "1"))
        self.assertEqual([t for th, t in w.posts if th == root], [])  # nothing planned for the flooded card
        self.assertTrue(any(t.startswith(f"{link(5)} mergeado.") for _, t in w.posts))  # the other card goes on
        self.assertEqual(len([1 for th, _ in w.posts if th is None]), 0)  # no duplicate card for the placed PR
        self.assertIn("::warning::A card thread is longer", log)
        self.assertNotIn("c1", log)

    def flooded_card_world(self, age_hours=3):
        """One live repository card [1] (tagged, assigned) whose thread is flooded; #1 is open and `age_hours` old."""
        w = World()
        sim = w.sim
        sim.clock -= age_hours * HOUR
        root = sim.new_card([1])
        sim.tag(root, [1])
        self.flooded_thread(w, root)
        sim.clock += age_hours * HOUR
        w.add_open(1, age_min=age_hours * 60)
        return w, root

    def run_flooded(self, w):
        with mock.patch.object(sweep, "HISTORY_PAGES", 3):
            return w.run()

    def test_a_flooded_only_card_older_than_busy_hours_plans_nothing_and_fails_the_run(self):
        # Mutants: plan_reads_unreadable (`readable = list(threads)`: the root alone looks unconfirmed and old, so an
        # alert is posted on every sweep) and no_plan_exit (`return 0, outputs` on the no-plan path).
        w, _ = self.flooded_card_world()
        for _ in range(2):
            code, outputs, _ = self.run_flooded(w)
            self.assertEqual((code, outputs["cards-failed"], outputs["planned-actions"]), (1, "1", "0"))
            self.assertEqual(w.posts, [])

    def test_a_flooded_live_legacy_card_keeps_its_open_pr_out_of_a_new_card(self):
        # Mutant blocked_not_placed (`pass` in place of `placed.update(numbers)`).
        w = World()
        sim = w.sim
        sim.clock -= 5 * HOUR
        root = sim.legacy_card(5)
        self.flooded_thread(w, root)
        sim.clock += 5 * HOUR
        w.add_open(5, age_min=300)
        code, outputs, _ = self.run_flooded(w)
        self.assertEqual((code, outputs["cards-failed"]), (1, "1"))
        self.assertEqual(w.posts, [])

    def test_a_flooded_live_repository_card_stops_a_second_card_from_opening(self):
        # Mutant no_new_ignores_blocked (the `and not any(k == "new" ...)` clause dropped): #3 joined the card in a
        # reply the reader cannot reach, so only the card's own first message lists #1.
        w, _ = self.flooded_card_world(age_hours=1)
        w.add_open(3, age_min=300)
        code, outputs, _ = self.run_flooded(w)
        self.assertEqual((code, outputs["cards-failed"]), (1, "1"))
        self.assertEqual([t for th, t in w.posts if th is None], [])
        self.assertEqual(w.posts, [])

    def test_a_flooded_ended_card_thread_is_dropped(self):
        w = self.thread_world()
        root = w.sim.new_card([1])
        w.sim.react(root, "done-2")
        self.flooded_thread(w, root)
        with mock.patch.object(sweep, "HISTORY_PAGES", 3):
            code, outputs, log = w.run()
        self.assertEqual((code, outputs["cards-failed"]), (0, "0"))
        self.assertTrue(any(t.startswith(f"{link(5)} mergeado.") for _, t in w.posts))
        self.assertNotIn("::warning::A card thread", log)

    def legacy_first_then_target(self):
        """An ending legacy card (#5) is the first entry; the target card [1, 2] has #2 recorded closed."""
        w = World()
        sim = w.sim
        sim.clock = T0
        sim.legacy_card(5)
        root = sim.new_card([1, 2])
        sim.tag(root, [1, 2])
        sim.hob(root, sweep.line_closed(CFG, 2))
        sim.clock = T0 + 600 * MIN
        w.add_open(1)
        w.pulls[5] = gh_pr(5, T0, state="closed", merged_at=sim.clock - 5 * MIN, closed_at=sim.clock - 5 * MIN)
        w.pulls[2] = gh_pr(2, T0, state="closed", closed_at=sim.clock - 30 * MIN)
        w.comments[2] = [{"user": HUMAN, "body": f"c{i}"} for i in range(20)]
        return w

    def test_a_replanned_recorded_closed_member_reads_no_comment_or_event_page(self):
        w = self.legacy_first_then_target()
        code, _, log = self.go(w)
        self.assertEqual(code, 0)
        self.assertEqual(w.posts[0][1], f"{link(5)} mergeado.")  # the legacy card went first
        self.assertFalse([p for p in w.gh_paths if "/issues/2/" in p])
        self.assertNotIn("::warning::PR #2:", log)

    def test_a_member_merged_after_the_snapshot_is_seen_when_its_card_is_replanned(self):
        w = self.legacy_first_then_target()
        merged = gh_pr(2, T0, state="closed", merged_at=w.sim.clock - 1 * MIN, closed_at=w.sim.clock - 1 * MIN)

        original = w._post

        def post(params):
            answer = original(params)
            if params["text"] == f"{link(5)} mergeado.":  # the first card is done; #2 merges before the second one
                w.pulls[2] = merged
            return answer

        w._post = post
        w.comments[2] = []
        code, _, _ = self.go(w)
        self.assertEqual(code, 0)
        self.assertIn(f"{link(2)} mergeado.", [t for _, t in w.posts])

    def test_the_open_list_is_still_a_hard_cap(self):
        w = World()
        for n in range(1, 12):
            w.add_open(n)
        with mock.patch.object(sweep, "GH_MAX_PAGES", 3), self.assertRaises(sweep.SweepError):
            w.run()


class ResumeWaits(unittest.TestCase):
    """A resumed card waits for Severino before the label goes out."""

    def lost(self, mode):
        w = World()
        sim = w.sim
        root = sim.root(sweep.first_message(CFG, [1]))
        sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        sim.hob(root, f"<@{SEV}> medium")
        sim.sev(root, "Algo deu errado ao criar a tarefa. :error-win:")
        sim.clock += 11 * MIN
        w.open = [gh_pr(1, sim.clock - 100 * MIN)]
        w.severino = mode
        return w, root

    def test_no_pending_after_the_priority_answer_stops_before_the_label(self):
        w, root = self.lost("no_pending")
        code, outputs, _ = w.run()
        self.assertEqual([t for th, t in w.posts if th == root], [f"<@{SEV}> medium"])
        self.assertEqual((code, outputs["cards-failed"]), (1, "1"))

    def test_a_silent_severino_is_a_bounded_wait_before_the_label(self):
        w, root = self.lost("silent")
        code, outputs, log = w.run()
        self.assertEqual([t for th, t in w.posts if th == root], [f"<@{SEV}> medium"])
        self.assertEqual((code, outputs["cards-failed"]), (1, "1"))
        self.assertIn("Timed out", log)


class RateLimits(unittest.TestCase):
    CFG = {"slack_token": "tok", "channel_id": CHANNEL_ID, "severino": SEV, "agent": AGENT}

    def test_slack_call_waits_out_a_rate_limit_within_the_budget(self):
        answers = [{"ok": False, "error": "ratelimited", "retry_after": 3}, {"ok": True, "x": 1}]
        slept = []
        with mock.patch.object(sweep, "http_post", side_effect=answers), mock.patch.object(sweep, "sleep", slept.append):
            self.assertEqual(sweep.slack_call(self.CFG, "m", {}, "a read")["x"], 1)
        self.assertEqual(slept, [3])

    def test_slack_call_gives_up_when_the_budget_runs_out(self):
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            self.assertLess(len(slept), 5, "the budget never ran out")

        limited = {"ok": False, "error": "ratelimited", "retry_after": 200}
        with mock.patch.object(sweep, "http_post", return_value=limited), mock.patch.object(sweep, "sleep", sleep):
            with self.assertRaises(sweep.SweepError):
                sweep.slack_call(self.CFG, "m", {}, "a read")
        self.assertEqual(slept, [200])

    def test_slack_call_still_fails_on_any_other_error(self):
        with mock.patch.object(sweep, "http_post", return_value={"ok": False, "error": "channel_not_found"}):
            with self.assertRaises(sweep.SweepError):
                sweep.slack_call(self.CFG, "m", {}, "a read")

    def test_http_post_reads_retry_after_from_a_429(self):
        for header, expected in (({"Retry-After": "7"}, 7), ({"Retry-After": "soon"}, None), ({"X": "1"}, None)):
            exc = sweep.urllib.error.HTTPError("https://slack.test", 429, "Too Many", header, io.BytesIO(b""))
            with mock.patch.object(sweep.urllib.request, "urlopen", side_effect=exc):
                answer = sweep.http_post("m", "tok", {})
            exc.close()
            self.assertEqual((answer["error"], answer.get("retry_after")), ("ratelimited", expected))

    def test_a_wait_poll_that_is_rate_limited_then_sees_severinos_reply(self):
        reply = {"ts": "1766400100.000000", "user": SEV, "text": "Tarefa criada ✅\n• <https://m.example/t/1|MAP-1>"}
        answers = [{"ok": False, "error": "ratelimited"}, {"ok": True, "messages": [reply]}]
        with mock.patch.object(sweep, "http_post", side_effect=answers), mock.patch.object(sweep, "sleep"):
            runner = sweep.Runner(self.CFG)
            text = runner.wait_severino("1766400000.000000", "1766400050.000000", lambda t: True, "a step")
        self.assertEqual(text, reply["text"])

    def test_a_wait_poll_with_a_real_error_fails(self):
        with mock.patch.object(sweep, "http_post", return_value={"ok": False, "error": "channel_not_found"}):
            with self.assertRaises(sweep.SweepError):
                sweep.Runner(self.CFG).wait_severino("1.0", "1.0", lambda t: True, "a step")


class HistoryStops(unittest.TestCase):
    def cfg(self):
        return dict(CFG, channel_id=CHANNEL_ID, slack_token=SLACK_TOKEN, history_days=90)

    def test_the_scan_stops_past_the_window_once_one_repository_card_is_seen(self):
        w = World()
        sim = w.sim
        sim.clock = T0 - 10 * 86400
        for _ in range(10):
            sim.root("chatter", user=PERSON)
        sim.clock = T0
        card = sim.new_card([100])
        sim.clock = T0 + 100 * 86400
        for _ in range(5):
            sim.root("chatter", user=PERSON)
        with w.patches():
            roots = sweep.read_history(self.cfg(), T0 + 99 * 86400, T0 + 101 * 86400)
        self.assertEqual([m["ts"] for m in roots], [card])
        self.assertEqual(w.slack_methods.count("conversations.history"), 3)  # 5 newer chatter and the card fill 3 pages; 5 more would follow

    def test_the_window_warning_is_printed_only_when_the_stop_rule_was_missed(self):
        for stop_before, expected in ((0, True), (T0 - 86400, False)):
            w = World()
            w.sim.clock = T0
            for _ in range(3):
                w.sim.root("chatter", user=PERSON)
            buffer = io.StringIO()
            with w.patches(), contextlib.redirect_stdout(buffer):
                sweep.read_history(self.cfg(), stop_before, T0 + 100)
            self.assertEqual("The history window" in buffer.getvalue(), expected, stop_before)


class ActionFile(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(HERE, "action.yml"), encoding="utf-8") as fh:
            self.text = fh.read()

    def test_values_reach_the_script_only_through_env(self):
        run_block = self.text.split("run: |", 1)[1]
        self.assertNotIn("${{", run_block)
        self.assertIn('python3 -I "$GITHUB_ACTION_PATH/sweep.py"', run_block)
        self.assertEqual(len(re.findall(r"^\s+run:", self.text, re.M)), 1)
        self.assertNotIn("uses: actions/", self.text)

    def test_every_input_is_kebab_case_with_a_default_unless_required(self):
        inputs = re.search(r"^inputs:\n(.*?)^outputs:", self.text, re.S | re.M).group(1)
        names = re.findall(r"^  ([a-z0-9-]+):$", inputs, re.M)
        self.assertEqual(len(names), 16)
        for name in names:
            block = re.search(rf"^  {name}:\n((?:    .*\n)+)", inputs, re.M).group(1)
            self.assertTrue(("required: true" in block) != ("default:" in block), name)
            self.assertIn(f"inputs.{name}", self.text)

    def test_every_input_reaches_the_env_name_the_sweep_reads(self):
        env = dict(re.findall(r"^        ([A-Z_]+): \$\{\{ inputs\.([a-z0-9-]+) \}\}$", self.text, re.M))
        renamed = {"GH_TOKEN": "github-token", "SEVERINO": "task-bot-user-id"}
        for name, given in env.items():
            self.assertEqual(given, renamed.get(name, name.lower().replace("_", "-")), name)
        self.assertEqual(env["ONLY_PRS"], "only-prs")

    def test_outputs_include_a_boolean_acted(self):
        self.assertIn("acted:", self.text)
        self.assertIn("steps.sweep.outputs.acted", self.text)

    def test_dry_run_defaults_to_false_and_the_repo_is_not_an_input(self):
        self.assertRegex(self.text, r"dry-run:\n(?:    .*\n)*?    default: 'false'")
        self.assertNotIn("repository:", self.text.split("outputs:")[0])


# ----------------- Probe tests for the PR 145 Radagast findings -----------------
SLACK_LIMIT = sweep.MAX_TEXT  # Runner.post refuses anything longer


class TextLength(unittest.TestCase):
    """F1: no text Hob-bot posts may pass the 3,800 characters Runner.post allows."""

    def test_a_large_burst_keeps_the_first_message_under_the_limit_and_joins_the_rest(self):
        sim = Sim(T0 + 600 * MIN)
        numbers = list(range(1000, 1070))
        gh = gh_of([pr(n, T0) for n in numbers[:-1]] + [pr(numbers[-1], T0, "high")])
        open_card = actions(sim.plan(gh), "open_card")[0]
        self.assertLessEqual(len(open_card["text"]), SLACK_LIMIT)
        self.assertIn(numbers[-1], open_card["prs"])  # the highest priority is listed, so a resume answers it
        self.assertEqual(open_card["priority"], "high")
        self.assertEqual(sweep.classify_root(CFG, {"user": HOB, "text": open_card["text"]}), ("new", open_card["prs"]))
        sim.sweep(gh)
        card = sweep.parse_thread(CFG, sim.thread_list()[0])
        self.assertEqual(sorted(card.members), numbers)  # the rest joined through the normal join path
        self.assertEqual(len(sim.threads), 1)
        sim.clock += HOUR
        self.assertNotIn("open", [e["kind"] for e in sim.plan(gh)])

    def test_a_long_update_is_posted_in_messages_under_the_limit(self):
        w = World()
        sim = w.sim
        numbers = list(range(1000, 1060))
        sim.clock -= 3 * HOUR
        root = sim.new_card(numbers)
        sim.tag(root, numbers[:5])
        sim.clock += 3 * HOUR
        for n in numbers:
            w.pulls[n] = gh_pr(n, T0, state="closed", closed_at=sim.clock - HOUR)
            w.events[n] = [{"event": "closed", "actor": BOT}]
        w.closed.append(gh_pr(numbers[0], T0, state="closed", closed_at=sim.clock - HOUR, updated=sim.clock - HOUR))
        w.run()
        updates = [t for th, t in w.posts if th == root and not t.startswith("<@")]
        self.assertGreater(len(updates), 1)
        self.assertTrue(all(len(t) <= SLACK_LIMIT for _, t in w.posts))
        self.assertTrue(updates[-1].endswith(sweep.END_DELETE))
        self.assertFalse(any(sweep.END_DELETE in t for t in updates[:-1]))
        card = sweep.parse_thread(CFG, sim.thread_list()[0])
        self.assertTrue(all(card.members[n].state == "closed" for n in numbers))

    def test_a_long_watchdog_alert_is_cut_and_the_rest_follow(self):
        sim = Sim(T0 + 600 * MIN)
        numbers = list(range(10000, 10070))
        root = sim.new_card(numbers)
        sim.tag(root, numbers)
        sim.tag(root, numbers, "retry")
        sim.clock += 3 * HOUR
        gh = gh_of([pr(n, T0) for n in numbers])
        alerted = []
        for _ in range(3):
            alert = actions(sim.plan(gh), "alert")
            if not alert:
                break
            self.assertLessEqual(len(alert[0]["text"]), SLACK_LIMIT)
            alerted += alert[0]["prs"]
            sim.hob(root, alert[0]["text"])
        self.assertEqual(sorted(alerted), numbers)


class StrandedEnd(unittest.TestCase):
    """F2: a live card whose last close left the lookback still ends."""

    def test_a_card_whose_last_close_left_the_lookback_still_ends(self):
        w = World()
        sim = w.sim
        root = sim.new_card([5])
        sim.tag(root, [5])
        closed_at = sim.clock
        sim.hob(root, sweep.line_merged(CFG, 5))
        sim.clock += 73 * HOUR  # past closed-lookback-hours (72)
        w.pulls[5] = gh_pr(5, T0, state="closed", merged_at=closed_at, closed_at=closed_at)
        code, _, _ = w.run()
        texts = [t for _, t in w.posts]
        self.assertEqual(code, 0)
        self.assertIn(sweep.END_DONE, texts)
        self.assertIn(f"<@{SEV}> done", texts)

    def test_no_pr_and_no_card_posts_nothing(self):
        w = World()
        code, outputs, _ = w.run()
        self.assertEqual((code, outputs["acted"], w.posts), (0, "false", []))

    def test_a_quiet_repository_reads_a_bounded_history_and_does_not_warn(self):
        """F2: no PR anchors the scan, so a long history without a card stops at the history-days window."""
        w = World()
        sim = w.sim
        now = sim.clock
        for day in range(100, 0, -1):
            sim.clock = now - day * 86400
            sim.root("chatter", user=PERSON)
        sim.clock = now
        with mock.patch.object(sweep, "HISTORY_PAGES", 20):
            code, outputs, log = w.run(HISTORY_DAYS="3")
        self.assertEqual((code, outputs["acted"], w.posts), (0, "false", []))
        self.assertLessEqual(w.slack_methods.count("conversations.history"), 4)
        self.assertNotIn("::warning::", log)

    def test_a_quiet_repository_with_more_pages_than_the_cap_in_the_window_is_silent(self):
        """The window holds more pages than HISTORY_PAGES and no repository root: no post, exit 0, no warning."""
        w = World()
        sim = w.sim
        now = sim.clock
        for i in range(12):
            sim.clock = now - 60 - i * 60
            sim.root("chatter", user=PERSON)
        sim.clock = now
        with mock.patch.object(sweep, "HISTORY_PAGES", 3):
            code, outputs, log = w.run(HISTORY_DAYS="30")
        self.assertEqual((code, outputs["acted"], w.posts), (0, "false", []))
        self.assertEqual(w.slack_methods.count("conversations.history"), 3)
        self.assertNotIn("::warning::", log)

    def test_a_quiet_repository_stops_at_the_first_card_past_a_day(self):
        w = World()
        sim = w.sim
        now = sim.clock
        for day in range(60, 5, -1):
            sim.clock = now - day * 86400
            sim.root("chatter", user=PERSON)
        sim.clock = now - 5 * 86400
        sim.new_card([9])
        sim.clock = now
        sim.root("chatter", user=PERSON)
        w.pulls[9] = gh_pr(9, T0, state="closed", closed_at=now - 5 * 86400)
        code, _, log = w.run()
        self.assertEqual(code, 0)
        self.assertLessEqual(w.slack_methods.count("conversations.history"), 2)
        self.assertNotIn("::warning::", log)


class ReopenAtLookup(unittest.TestCase):
    """F4: a member that the lookup reads open is open, never the record's stale close."""

    def test_a_member_read_open_at_the_lookup_blocks_the_end(self):
        w = World()
        sim = w.sim
        root = sim.new_card([5, 6])
        sim.tag(root, [5, 6])
        closed_at = sim.clock
        sim.hob(root, f"{link(5)} fechado sem merge.\n{link(6)} fechado sem merge.")
        sim.clock += 2 * HOUR
        w.pulls[5] = gh_pr(5, T0)  # reopened after the open list was read
        w.pulls[6] = gh_pr(6, T0, state="closed", closed_at=closed_at)
        w.closed.append(gh_pr(6, T0, state="closed", closed_at=closed_at, updated=sim.clock - MIN))

        def merged_before_reread(reads):
            if reads == 2:
                w.pulls[5] = gh_pr(5, T0, state="closed", merged_at=sim.clock, closed_at=sim.clock)

        w.on_open_read = merged_before_reread
        w.run()
        texts = [t for _, t in w.posts]
        self.assertNotIn(f"<@{SEV}> delete", texts)
        self.assertFalse(any(sweep.END_DELETE in t for t in texts))
        self.assertIn(sweep.line_reopened(CFG, 5), texts)


class CaseOnlyRename(unittest.TestCase):
    """F7: a case-only rename keeps the live card and its record."""

    def test_old_casing_roots_lines_and_tags_still_parse(self):
        old = dict(CFG, repo="LerianStudio/Example")
        sim = Sim(T0 + 600 * MIN)
        root = sim.root(sweep.first_message(old, [1, 2]))
        sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        sim.hob(root, f"<@{SEV}> medium")
        sim.sev(root, "Tarefa criada ✅\n• <https://map.example/t/7|MAP-7>")
        sim.hob(root, f"<@{SEV}> label security")
        sim.sev(root, "<https://map.example/t/7|MAP-7> classificada como `security`.")
        sim.hob(root, sweep.tag_text(old, "first", [1, 2], "MAP-7"))
        sim.hob(root, sweep.line_merged(old, 1))
        card = sweep.parse_thread(CFG, sim.thread_list()[0])
        self.assertIsNotNone(card)
        self.assertEqual(card.members[1].state, "merged")
        self.assertEqual(card.tags[0].prs, [1, 2])
        sim.clock += 3 * HOUR
        plans = sweep.plan(gh_of([pr(2, T0)], {1: merged(T0)}), sim.thread_list(), sim.clock, CFG)
        self.assertNotIn("open", [e["kind"] for e in plans])


class OwnerTagSkipsTrackedOnly(unittest.TestCase):
    """L1: the owner-recovery tag names normal members first."""

    def test_a_tracked_only_member_is_not_named(self):
        cfg = dict(CFG, batch_max=1)
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([200], assigned=False)
        sim.hob(root, sweep.line_joined(cfg, 100, "medium", tracked_only=True))
        sim.tag(root, [200])
        sim.clock += HOUR
        sim.hob(root, f"{link(100)} mergeado.\n{link(200)} mergeado.")
        sim.clock += HOUR
        gh = gh_of([], {100: merged(sim.clock - 2 * HOUR), 200: merged(sim.clock - 2 * HOUR)})
        tags = actions(sweep.plan(gh, sim.thread_list(), sim.clock, cfg), "tag")
        self.assertEqual([a["prs"] for a in tags], [[200]])


class LabelAlertNamesTheClassification(unittest.TestCase):
    """L2: the label alert names the label that was sent."""

    def test_label_alert_uses_the_configured_classification(self):
        cfg = dict(CFG, classification="dependencies")
        text = sweep.alert_command_text(cfg, "label")
        self.assertIn("a label dependencies", text)
        self.assertNotIn("security", text)
        self.assertEqual(sweep._alert_key(text), "label")
        self.assertTrue(sweep.is_severino_safe(text, {f"<!subteam^{ALERT}>"}))


HELP = ("🤖 *Comandos do Severino:*\n\n*Criação de Tarefas:*\n"
        " • `@severino [descrição da tarefa]` - Criar nova tarefa (o bot perguntará a prioridade)")
PENDING = ("Esta thread já tem uma tarefa aguardando prioridade. "
           "Responda com `@severino low`, `medium`, `high` ou `urgent`.")
CANCEL = "O card <https://map.example/t/7|MAP-7> foi movido para *CANCELED* :x:"
START = "O card <https://map.example/t/7|MAP-7> foi movido para *IN PROGRESS* :hourglass-2:"
REVIEW = "O card <https://map.example/t/7|MAP-7> foi movido para *TO REVIEW* :review:"
DONE_SUM = "📝 *Resumo da atividade* <https://map.example/t/7|MAP-7>:\n\nok"
DELETED = "O card <https://map.example/t/7|MAP-7> foi deletado :deleted:"


class F3LostConfirmation(unittest.TestCase):
    """Severino created the task and saved the thread mapping, but "Tarefa criada" was never posted. Real Severino
    answers a priority word in a mapped thread with its help text (slack_events.py:231-236, 321-322)."""

    def setUp(self):
        self.sim = Sim(T0 + 600 * MIN)
        self.root = self.sim.root(sweep.first_message(CFG, [1, 2]))
        self.gh = gh_of([pr(1, T0, "low"), pr(2, T0, "high")])
        self.sim.sev(self.root, f"<@{HOB}> qual a prioridade desta tarefa?")
        self.sim.hob(self.root, f"<@{SEV}> high")

    def test_help_after_the_answer_leads_to_the_convert_and_then_the_label(self):
        self.sim.sev(self.root, HELP)
        self.sim.clock += 11 * MIN
        act = self.sim.plan(self.gh)[0]["actions"]
        self.assertEqual([(a["type"], a["text"]) for a in act], [("convert", f"<@{SEV}> convert to task high")])
        self.sim.hob(self.root, act[0]["text"])
        self.sim.sev(self.root, "Esta thread já tem uma tarefa: <https://map.example/tarefas/7|MAP-7>")
        self.sim.clock += 11 * MIN
        self.assertEqual(types(self.sim.plan(self.gh)), ["label"])

    def test_no_create_alert_while_severino_answers_help(self):
        for _ in range(3):
            self.sim.clock += 11 * MIN
            plans = self.sim.plan(self.gh)
            for a in plans[0]["actions"]:
                self.sim.hob(self.root, a["text"])
                if a["type"] == "priority_answer":
                    self.sim.sev(self.root, HELP)
                elif a["type"] == "convert":
                    self.sim.sev(self.root, "Esta thread já tem uma tarefa: <https://map.example/tarefas/7|MAP-7>")
        card = sweep.parse_thread(CFG, self.sim.thread_list()[0])
        self.assertTrue(card.confirmed)
        self.assertEqual([k for _, k, _ in card.alerts], [])

    def test_help_from_a_person_or_before_the_answer_does_not_count(self):
        self.sim.reply(self.root, PERSON, HELP)
        self.sim.clock += 11 * MIN
        self.assertEqual(types(self.sim.plan(self.gh)), ["priority_answer"])
        sim = Sim(T0 + 600 * MIN)
        root = sim.root(sweep.first_message(CFG, [1]))
        sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        sim.sev(root, HELP)  # someone asked Severino for help before Hob-bot answered
        sim.hob(root, f"<@{SEV}> medium")
        sim.clock += 11 * MIN
        self.assertEqual(types(sim.plan(gh_of([pr(1, T0)]))), ["priority_answer"])

    def test_help_that_answers_a_person_who_mentioned_severino_does_not_count(self):
        """F3: Severino helps a person's `@severino help` or bare mention; that is no proof of a task."""
        self.sim.reply(self.root, PERSON, f"<@{SEV}> help")
        self.sim.sev(self.root, HELP)
        self.sim.clock += 11 * MIN
        self.assertEqual(types(self.sim.plan(self.gh)), ["priority_answer"])
        # A mention before Hob-bot's newest answer does not hide the help that answers that answer.
        sim = Sim(T0 + 600 * MIN)
        root = sim.root(sweep.first_message(CFG, [1]))
        sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        sim.reply(root, PERSON, f"<@{SEV}>")
        sim.sev(root, HELP)  # Severino answered that mention before Hob-bot answered
        sim.hob(root, f"<@{SEV}> medium")
        sim.sev(root, HELP)
        sim.clock += 11 * MIN
        self.assertEqual(types(sim.plan(gh_of([pr(1, T0)]))), ["convert"])
        # A mention after Severino's last message before the answer may own the help that follows the answer.
        sim = Sim(T0 + 600 * MIN)
        root = sim.root(sweep.first_message(CFG, [1]))
        sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        sim.reply(root, PERSON, "@severino")
        sim.hob(root, f"<@{SEV}> medium")
        sim.sev(root, HELP)
        sim.clock += 11 * MIN
        self.assertEqual(types(sim.plan(gh_of([pr(1, T0)]))), ["priority_answer"])
        # A help before any Hob-bot answer is no proof either.
        sim = Sim(T0 + 600 * MIN)
        root = sim.root(sweep.first_message(CFG, [1]))
        sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        sim.sev(root, HELP)
        sim.clock += 11 * MIN
        self.assertEqual(types(sim.plan(gh_of([pr(1, T0)]))), ["priority_answer"])

    def test_severinos_waiting_for_priority_reply_to_a_convert_leads_to_the_priority_answer(self):
        self.sim.sev(self.root, "Nenhuma tarefa pendente encontrada para definir prioridade. :error-win:")
        self.sim.hob(self.root, f"<@{SEV}> convert to task high")
        self.sim.sev(self.root, PENDING)
        self.sim.clock += 11 * MIN
        act = self.sim.plan(self.gh)[0]["actions"]
        self.assertEqual([(a["type"], a["text"]) for a in act], [("priority_answer", f"<@{SEV}> high")])

    def test_the_resume_answers_the_priority_when_the_convert_gets_the_waiting_reply(self):
        w = World()
        root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        w.sim.hob(root, f"<@{SEV}> medium")
        w.sim.sev(root, "Nenhuma tarefa pendente encontrada para definir prioridade. :error-win:")
        w.sim.clock += 11 * MIN
        w.add_open(1, age_min=300)
        w.severino = "pending_task"
        code, outputs, _ = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(
            texts[:3], [f"<@{SEV}> convert to task medium", f"<@{SEV}> medium", f"<@{SEV}> label security"]
        )
        self.assertEqual((code, outputs["cards-failed"]), (0, "0"))

    def test_a_no_pending_severino_gives_a_person_during_a_convert_does_not_end_the_wait(self):
        w = World()
        root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        w.sim.hob(root, f"<@{SEV}> medium")
        w.sim.sev(root, SEV_HELP_TEXT)  # the plan is a convert
        w.sim.clock += 11 * MIN
        w.add_open(1, age_min=300)
        w.severino = "person_no_pending"
        code, outputs, log = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(texts[:2], [f"<@{SEV}> convert to task medium", f"<@{SEV}> label security"])
        self.assertNotIn("did not take the answer", log)
        self.assertEqual((code, outputs["cards-failed"]), (0, "0"))

    def test_a_persons_help_during_a_slow_create_does_not_start_a_convert(self):
        """Severino answers a person's `@severino help` while Hob-bot's priority answer is still creating the task.
        That help is not for Hob-bot: no convert, no second priority answer, and the card finishes on 'Tarefa criada'."""
        w = World()
        root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        w.sim.clock += 11 * MIN
        w.add_open(1, age_min=300)
        w.severino = "slow_create_person_help"
        code, outputs, log = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(texts[:2], [f"<@{SEV}> medium", f"<@{SEV}> label security"])
        self.assertFalse([t for t in texts if "convert" in t])
        self.assertEqual(len([t for t in texts if t == f"<@{SEV}> medium"]), 1)
        self.assertNotIn("::warning::", log)
        self.assertEqual((code, outputs["cards-failed"]), (0, "0"))

    def test_a_card_in_a_thread_longer_than_one_page_of_replies_finishes_in_one_run(self):
        """The wait reads only the replies after Hob-bot's post (one page), so a long thread does not hide Severino's
        answer; the help guard takes what was read before the post from the plan."""
        w = World()
        root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        for i in range(1200):
            w.sim.reply(root, "U0CHATTY", f"chatter {i}")
        w.sim.clock += 11 * MIN
        w.add_open(1, age_min=300)
        code, outputs, log = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(texts[:2], [f"<@{SEV}> medium", f"<@{SEV}> label security"])
        self.assertNotIn("::warning::", log)
        self.assertEqual((code, outputs["cards-failed"]), (0, "0"))

    def test_a_plain_text_mention_of_severino_mid_create_does_not_start_a_convert(self):
        """Severino reacts to a plain-text `@severino` too (is_bot_mentioned), so its help may be a person's."""
        w = World()
        root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        w.sim.clock += 11 * MIN
        w.add_open(1, age_min=300)
        w.severino = "slow_create_plain_help"
        code, outputs, log = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(texts[:2], [f"<@{SEV}> medium", f"<@{SEV}> label security"])
        self.assertFalse([t for t in texts if "convert" in t])
        self.assertEqual((code, outputs["cards-failed"]), (0, "0"))

    def test_a_mention_just_before_the_answer_owns_the_help_just_after_it(self):
        """A person mentions Severino after its prompt and before Hob-bot's answer; the help that lands after the
        answer may be for the person, so the wait goes on to 'Tarefa criada' and no convert is posted."""
        w = World()
        root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        w.sim.reply(root, PERSON, f"<@{SEV}> help")
        w.sim.clock += 11 * MIN
        w.add_open(1, age_min=300)
        w.severino = "help_after_answer"
        code, outputs, log = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(texts[:2], [f"<@{SEV}> medium", f"<@{SEV}> label security"])
        self.assertFalse([t for t in texts if "convert" in t])
        self.assertEqual((code, outputs["cards-failed"]), (0, "0"))

    def test_a_person_answering_the_pending_entry_stops_the_planned_convert_from_answering_too(self):
        """R2: Severino drops the pending entry only after a create returns, so when a person mentioned Severino
        after the plan read and the convert gets 'aguardando prioridade', Hob-bot's priority answer could create a
        second task. The card stops, content-free, and counts as failed like the help case."""
        w = World()
        root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        w.sim.hob(root, f"<@{SEV}> medium")
        w.sim.sev(root, NO_PENDING)
        w.sim.clock += 11 * MIN
        w.add_open(1, age_min=300)
        w.severino = "person_answers_pending"
        code, outputs, log = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(texts, [f"<@{SEV}> convert to task medium"])
        self.assertEqual((code, outputs["cards-failed"]), (1, "1"))
        self.assertIn("A person mentioned Severino while the task was pending", log)
        self.assertNotIn("high", log)

    def test_a_person_answering_in_the_same_poll_page_after_the_waiting_reply_stops_the_card(self):
        """R2: Severino's 'aguardando prioridade' and a person's '@severino high' sit in one poll page; the wait
        returns on the first, so the person's mention must still be recorded: no second priority answer."""
        w = World()
        root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        w.sim.hob(root, f"<@{SEV}> medium")
        w.sim.sev(root, NO_PENDING)
        w.sim.clock += 11 * MIN
        w.add_open(1, age_min=300)
        w.severino = "pending_then_person"
        code, outputs, log = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(texts, [f"<@{SEV}> convert to task medium"])
        self.assertEqual((code, outputs["cards-failed"]), (1, "1"))
        self.assertIn("A person mentioned Severino while the task was pending", log)

    def test_a_person_answering_after_the_wait_returned_stops_the_card_before_the_inline_answer(self):
        """R2: the person's answer lands after the wait read its page and before Hob-bot's inline priority answer;
        the card reads the thread once more and stops."""

        class Late(World):
            injected = False

            def http_post(self, method, token, params):
                answer = super().http_post(method, token, params)
                if method == "conversations.replies" and params.get("oldest") and not self.injected:
                    if any(m.get("text") == PENDING for m in answer.get("messages") or []):
                        self.injected = True
                        self.sim.reply(params["ts"], PERSON, f"<@{SEV}> high")
                return answer

        w = Late()
        root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        w.sim.hob(root, f"<@{SEV}> medium")
        w.sim.sev(root, NO_PENDING)
        w.sim.clock += 11 * MIN
        w.add_open(1, age_min=300)
        w.severino = "pending_task"
        code, outputs, log = w.run()
        self.assertTrue(w.injected)
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(texts, [f"<@{SEV}> convert to task medium"])
        self.assertEqual((code, outputs["cards-failed"]), (1, "1"))
        self.assertIn("A person mentioned Severino while the task was pending", log)

    def test_a_help_triggered_convert_answered_with_waiting_for_priority_stops_the_card_until_the_next_sweep(self):
        """The first create may still be running, so the run does not answer the priority a second time; the next
        sweep, after the resend gap, answers it once."""
        w = World()
        root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        w.sim.clock += 11 * MIN
        w.add_open(1, age_min=300)
        w.severino = "help_then_pending"
        code, outputs, log = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(texts, [f"<@{SEV}> medium", f"<@{SEV}> convert to task medium"])
        self.assertEqual((code, outputs["cards-failed"]), (1, "1"))
        self.assertIn("still creating", log)
        w.sim.clock += 11 * MIN
        code, outputs, log = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(
            texts[:4],
            [f"<@{SEV}> medium", f"<@{SEV}> convert to task medium", f"<@{SEV}> medium", f"<@{SEV}> label security"],
        )
        self.assertEqual(len([t for t in texts if t == f"<@{SEV}> medium"]), 2)
        self.assertEqual((code, outputs["cards-failed"]), (0, "0"))

    def test_the_colon_form_of_the_help_emoji_counts(self):
        self.sim.sev(self.root, HELP.replace("🤖", ":robot_face:"))
        self.sim.clock += 11 * MIN
        self.assertEqual(types(self.sim.plan(self.gh)), ["convert"])


class RacesAfterThePlanRead(unittest.TestCase):
    """What lands in a card's thread after the sweep read it and before Hob-bot's first post."""

    def world(self, severino):
        """A World that runs `inject(world, root)` once, in the window after the newest read of the card's thread;
        `when` says which read opens the window: "first" (the snapshot read) or "last" (any read, right before the
        post that closes it)."""
        outer = self

        class Raced(World):
            def __init__(self):
                super().__init__()
                self.inject = None
                self.when = "first"
                self.root = None
                self.reads = 0
                self.armed = False

            def http_post(self, method, token, params):
                answer = super().http_post(method, token, params)
                if method == "conversations.replies" and not params.get("oldest") and params.get("ts") == self.root:
                    self.reads += 1
                    if self.inject and (self.when == "last" or self.reads == 1):
                        if self.when == "first":
                            self.inject(self, self.root)
                            self.inject = None
                        else:
                            self.armed = True
                return answer

            def _post(self, params):
                if self.armed and params.get("thread_ts") == self.root:
                    self.armed = False
                    inject, self.inject = self.inject, None
                    inject(self, self.root)
                return super()._post(params)

        w = Raced()
        w.severino = severino
        return w

    def test_a_convert_a_person_posts_after_the_read_is_not_followed_by_a_second_one(self):
        """The first entry is planned again right before its first post, like every later one: the person's convert
        (and Severino's task) that landed after the sweep's read is seen, so no second convert (second Map task)."""
        w = self.world("auto")
        root = w.root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        w.sim.hob(root, f"<@{SEV}> medium")
        w.sim.sev(root, NO_PENDING)
        w.sim.clock += 40 * MIN
        w.add_open(1, age_min=600)

        def inject(world, thread):
            world.sim.reply(thread, PERSON, f"<@{SEV}> convert to task high")
            world.sim.sev(thread, "Tarefa criada ✅\n• <https://map.example/t/1|MAP-1>")

        w.inject = inject
        code, outputs, log = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertFalse([t for t in texts if "convert" in t], texts)
        self.assertEqual(texts[:1], [f"<@{SEV}> label security"])
        self.assertEqual((code, outputs["cards-failed"]), (0, "0"))

    def test_a_mention_between_the_read_and_the_answer_owns_the_help_just_after_it(self):
        """A person mentions Severino after the card's newest read and before Hob-bot's priority answer, and
        Severino's help for them lands after the answer: the wait sees the mention (its poll starts at the read),
        so that help is not Hob-bot's and no convert goes out."""
        w = self.world("help_after_answer")
        root = w.root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        w.sim.clock += 11 * MIN
        w.add_open(1, age_min=300)
        w.when = "last"
        w.inject = lambda world, thread: world.sim.reply(thread, PERSON, f"<@{SEV}> help")
        code, outputs, log = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(texts[:2], [f"<@{SEV}> medium", f"<@{SEV}> label security"])
        self.assertFalse([t for t in texts if "convert" in t], texts)
        self.assertNotIn("::warning::", log)
        self.assertEqual((code, outputs["cards-failed"]), (0, "0"))

    def test_a_person_answering_between_the_read_and_the_convert_stops_the_card_before_the_priority_answer(self):
        """R2: a person's '@severino high' lands after the card's newest read and before Hob-bot's convert; the
        convert gets 'aguardando prioridade', but the person's answer may be creating the task: no second answer."""
        w = self.world("pending_task")
        root = w.root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        w.sim.hob(root, f"<@{SEV}> medium")
        w.sim.sev(root, NO_PENDING)
        w.sim.clock += 11 * MIN
        w.add_open(1, age_min=300)
        w.when = "last"
        w.inject = lambda world, thread: world.sim.reply(thread, PERSON, f"<@{SEV}> high")
        code, outputs, log = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(texts, [f"<@{SEV}> convert to task medium"])
        self.assertEqual((code, outputs["cards-failed"]), (1, "1"))
        self.assertIn("A person mentioned Severino while the task was pending", log)

    def test_a_help_for_a_person_after_the_read_moves_the_floor_so_hob_bots_own_help_counts(self):
        """A person's `@severino help` is in the thread at the read; Severino's help for them lands after the read
        and before Hob-bot's priority answer. That help is already answered: the floor moves past it, the mention
        no longer covers Hob-bot's own help, and the convert follows."""
        w = self.world("has_task")
        root = w.root = w.sim.root(sweep.first_message(CFG, [1]))
        w.sim.sev(root, f"<@{HOB}> qual a prioridade desta tarefa?")
        w.sim.hob(root, f"<@{SEV}> medium")
        w.sim.reply(root, PERSON, f"<@{SEV}> help")
        w.sim.clock += 11 * MIN
        w.add_open(1, age_min=300)
        w.when = "last"
        w.inject = lambda world, thread: world.sim.sev(thread, SEV_HELP_TEXT)
        code, outputs, log = w.run()
        texts = [t for th, t in w.posts if th == root]
        self.assertEqual(texts[:3], [f"<@{SEV}> medium", f"<@{SEV}> convert to task medium", f"<@{SEV}> label security"])
        self.assertNotIn("::warning::", log)
        self.assertEqual((code, outputs["cards-failed"]), (0, "0"))


class PersonCommandResendGap(unittest.TestCase):
    """A person's Severino command in the card thread may still be creating the task: the resend gap holds after it,
    and it is never one of Hob-bot's attempts."""

    def setUp(self):
        self.sim = Sim(T0 + 600 * MIN)
        self.root = self.sim.root(sweep.first_message(CFG, [1]))
        self.gh = gh_of([pr(1, T0, "low")])

    def test_g1_the_sweep_does_not_answer_the_prompt_meant_for_the_person(self):
        self.sim.reply(self.root, PERSON, f"<@{SEV}> convert to task")
        self.sim.sev(self.root, f"<@{PERSON}> qual a prioridade desta tarefa?\n\nEscolha uma opção:")
        self.sim.clock += 2
        self.assertEqual(types(self.sim.plan(self.gh)), [])
        self.sim.clock += 11 * MIN
        self.assertEqual(types(self.sim.plan(self.gh)), ["priority_answer"])

    def test_g2_the_sweep_does_not_convert_inside_a_persons_create(self):
        self.sim.sev(self.root, f"<@{HOB}> qual a prioridade desta tarefa?")
        self.sim.hob(self.root, f"<@{SEV}> medium")
        self.sim.sev(self.root, NO_PENDING)
        self.sim.clock += 40 * MIN
        self.sim.reply(self.root, PERSON, f"<@{SEV}> convert to task high")
        self.sim.clock += 1
        self.assertEqual(types(self.sim.plan(self.gh)), [])
        self.sim.clock += 11 * MIN
        self.assertEqual(types(self.sim.plan(self.gh)), ["convert"])

    def test_the_silent_create_alert_waits_for_a_persons_create_in_flight(self):
        self.sim.clock += 3 * HOUR
        self.sim.reply(self.root, PERSON, f"<@{SEV}> convert to task high")
        self.sim.clock += 5
        self.assertEqual(types(self.sim.plan(self.gh)), [])
        self.sim.clock += 11 * MIN
        self.assertEqual([(a["type"], a["key"]) for e in self.sim.plan(self.gh) for a in e["actions"]], [("alert", "create")])

    def test_a_persons_command_is_not_one_of_the_three_attempts(self):
        self.sim.sev(self.root, f"<@{HOB}> qual a prioridade desta tarefa?")
        for _ in range(2):
            self.sim.hob(self.root, f"<@{SEV}> medium")
            self.sim.sev(self.root, NO_PENDING)
        self.sim.reply(self.root, PERSON, f"<@{SEV}> convert to task high")
        self.sim.clock += 11 * MIN
        self.assertEqual(types(self.sim.plan(self.gh)), ["convert"])  # two attempts so far: not an alert yet


class F6Reopened(unittest.TestCase):
    def card(self, replies, reactions):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([1, 2])
        sim.tag(root, [1, 2])
        for text in replies:
            sim.sev(root, text)
        for name in reactions:
            sim.react(root, name)
        return sim, root

    def parse(self, sim):
        return sweep.parse_thread(CFG, sim.thread_list()[0])

    def test_cancel_then_start_is_live(self):
        sim, _ = self.card([CANCEL, START], ["hourglass-2"])
        card = self.parse(sim)
        self.assertFalse(card.terminal)
        self.assertEqual(card.status, "IN PROGRESS")

    def test_done_then_review_is_live_even_if_the_old_reaction_stayed(self):
        sim, _ = self.card([DONE_SUM, REVIEW], ["done-2", "review"])
        self.assertFalse(self.parse(sim).terminal)

    def test_cancel_start_cancel_is_terminal(self):
        sim, _ = self.card([CANCEL, START, CANCEL], ["x"])
        self.assertTrue(self.parse(sim).terminal)

    def test_ack_after_cancel_stays_terminal(self):
        sim, _ = self.card([CANCEL], ["noted"])  # ack swaps the reaction, the Map task stays CANCELED
        self.assertTrue(self.parse(sim).terminal)

    def test_deleted_is_final(self):
        sim, _ = self.card([DELETED, START], ["hourglass-2"])
        self.assertTrue(self.parse(sim).terminal)
        sim, _ = self.card([START], ["deleted"])
        self.assertTrue(self.parse(sim).terminal)

    def test_a_terminal_reaction_without_terminal_text_stays_terminal(self):
        sim, _ = self.card([START], ["x"])  # the CANCELED reply was not read, the reaction was
        self.assertTrue(self.parse(sim).terminal)

    def test_a_reopened_card_takes_the_next_pr_instead_of_a_second_card(self):
        sim, root = self.card([CANCEL, START], ["hourglass-2"])
        sim.clock += 3 * HOUR
        gh = gh_of([pr(1, T0), pr(2, T0), pr(3, sim.clock - 90 * MIN)])
        plans = sim.plan(gh)
        self.assertNotIn("open_card", types(plans))
        self.assertEqual([e["card"] for e in plans], [root])
        lines = [l for a in actions(plans, "update") for l in a["lines"]]
        self.assertEqual(lines, [sweep.line_joined(CFG, 3, "medium")])

    def test_a_card_restarted_after_a_confirmed_done_is_ended_again_without_a_false_alert(self):
        """F6 follow-on: only the end commands after the latest end confirmation or reopen count."""
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([5])
        sim.tag(root, [5])
        sim.clock += HOUR
        gh = gh_of([], {5: merged(sim.clock - 40 * MIN)})
        self.assertEqual([k for k, _ in sim.sweep(gh)], ["update", "end"])
        for _ in range(4):
            sim.clock += HOUR
            sim.sev(root, START)  # a person or a late hand-off makes the finished card live again
            sim.clock += HOUR
            done = sim.sweep(gh)
            self.assertEqual([(k, a.get("attempt")) for k, a in done], [("end", 1)])
        card = self.parse(sim)
        self.assertEqual([k for _, k, _ in card.alerts], [])

    def test_a_restarted_card_whose_ends_fail_again_gets_its_own_alert(self):
        """R1: the alert de-duplication counts from the same point as the end attempts (the latest end confirmation
        or reopen), not from the end epoch, so an earlier alert does not silence the second one."""
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([5])
        sim.tag(root, [5])
        sim.sev_end = "refuse"
        sim.clock += HOUR
        gh = gh_of([], {5: merged(sim.clock - 40 * MIN)})
        self.assertEqual([k for k, _ in sim.sweep(gh)], ["update", "end"])
        for _ in range(2):
            sim.clock += HOUR
            self.assertEqual([k for k, _ in sim.sweep(gh)], ["end"])
        sim.clock += HOUR
        self.assertEqual([(k, a["key"]) for k, a in sim.sweep(gh)], [("alert", "done")])
        sim.sev_end = "ok"
        sim.clock += HOUR
        sim._severino_end(root, "done")  # a person finishes the card by hand
        sim.clock += HOUR
        sim.sev(root, START)  # and restarts it
        sim.sev_end = "refuse"
        for attempt in (1, 2, 3):
            sim.clock += HOUR
            self.assertEqual([(k, a.get("attempt")) for k, a in sim.sweep(gh)], [("end", attempt)])
        sim.clock += HOUR
        self.assertEqual([(k, a["key"]) for k, a in sim.sweep(gh)], [("alert", "done")])


class OnlyPrs(unittest.TestCase):
    """`only-prs`: a test-run filter on which unplaced PRs may open or join a card. Nothing else changes."""

    def only(self, *numbers):
        return dict(CFG, only_prs=frozenset(numbers))

    def test_read_config_accepts_numbers_and_spaces(self):
        for raw, want in (("142", {142}), ("121,142", {121, 142}), (" 121 , 142 ", {121, 142}),
                          ("1,1", {1}), (",".join(str(n) for n in range(1, 21)), set(range(1, 21))),
                          ("123456789", {123456789})):
            cfg = sweep.read_config(dict(ENV, ONLY_PRS=raw))
            self.assertEqual(cfg["only_prs"], frozenset(want), raw)
            self.assertIsInstance(cfg["only_prs"], frozenset)

    def test_read_config_empty_is_an_empty_frozenset(self):
        self.assertEqual(sweep.read_config(ENV)["only_prs"], frozenset())
        self.assertEqual(sweep.read_config(dict(ENV, ONLY_PRS="  "))["only_prs"], frozenset())

    def test_read_config_rejects_other_shapes(self):
        too_many = ",".join(str(n) for n in range(1, 22))
        for raw in ("abc", "#142", "1,,2", "0", "-1", "1,", ",1", "1 2", "1.5", too_many, "1234567890", "0,5",
                    "1\u0662", "1\uff14\uff12"):
            with self.assertRaisesRegex(sweep.SweepError, r"only-prs must be", msg=raw):
                sweep.read_config(dict(ENV, ONLY_PRS=raw))

    def test_the_open_card_replanned_after_another_card_keeps_the_filter(self):
        w = World()
        legacy = w.sim.legacy_card(5)
        w.pulls[5] = gh_pr(5, T0, state="closed", merged_at=w.sim.clock - 5 * HOUR, closed_at=w.sim.clock - 5 * HOUR)
        w.closed = [w.pulls[5]]
        for n in (6, 7):
            w.add_open(n, age_min=90)
        code, outputs, _ = w.run(ONLY_PRS="7")
        self.assertEqual((code, outputs["cards-opened"]), (0, "1"))
        new_root = next(th for th in w.sim.threads if th != legacy)
        first = next(t for th, t in w.posts if th is None or th == new_root)
        self.assertEqual(first, sweep.first_message(CFG, [7]))

    def test_no_card_only_the_listed_ready_pr_opens_it(self):
        sim = Sim(T0 + 600 * MIN)
        gh = gh_of([pr(1, sim.clock - 90 * MIN), pr(2, sim.clock - 80 * MIN), pr(3, sim.clock - 70 * MIN)])
        plans = sweep.plan(gh, sim.thread_list(), sim.clock, self.only(2))
        self.assertEqual(types(plans), ["open_card"])
        action = plans[0]["actions"][0]
        self.assertEqual(action["prs"], [2])
        self.assertEqual(action["text"], sweep.first_message(CFG, [2]))
        self.assertNotIn(url(1), action["text"])
        self.assertNotIn(url(3), action["text"])

    def test_the_others_stay_unplaced_and_a_later_sweep_without_the_input_places_them(self):
        sim = Sim(T0 + 600 * MIN)
        gh = gh_of([pr(1, sim.clock - 90 * MIN), pr(2, sim.clock - 80 * MIN), pr(3, sim.clock - 70 * MIN)])
        root = sim.new_card([2])
        sim.tag(root, [2])
        sim.clock += 10 * MIN
        plans = sweep.plan(gh, sim.thread_list(), sim.clock, self.only(2))
        self.assertEqual(plans, [])
        plans = sim.plan(gh)  # no input: the others join, as today
        self.assertEqual(sorted(int(m) for m in re.findall(r"/pull/(\d+)", actions(plans, "update")[0]["text"])),
                         [1, 3])

    def test_a_live_card_only_listed_ready_prs_join(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([1])
        sim.tag(root, [1])
        gh = gh_of([pr(1, T0), pr(2, sim.clock - 90 * MIN), pr(3, sim.clock - 80 * MIN)])
        plans = sweep.plan(gh, sim.thread_list(), sim.clock, self.only(3))
        update = actions(plans, "update")[0]
        self.assertEqual(update["prs"], [3])
        self.assertIn(url(3), update["text"])
        self.assertNotIn(url(2), update["text"])
        plans = sweep.plan(gh, sim.thread_list(), sim.clock, self.only(5))
        self.assertEqual(actions(plans, "update"), [])

    def test_a_listed_pr_inside_the_quiet_window_does_not_open_or_join(self):
        sim = Sim(T0 + 600 * MIN)
        gh = gh_of([pr(1, sim.clock - 90 * MIN), pr(2, sim.clock - 1 * MIN)])  # the newest one holds the window
        self.assertEqual(sweep.plan(gh, sim.thread_list(), sim.clock, self.only(1)), [])
        self.assertEqual(sweep.plan(gh, sim.thread_list(), sim.clock, self.only(2)), [])
        root = sim.new_card([9])
        sim.tag(root, [9])
        gh["open"].append(pr(9, T0))
        self.assertEqual(actions(sweep.plan(gh, sim.thread_list(), sim.clock, self.only(1)), "update"), [])
        self.assertEqual(actions(sweep.plan(gh, sim.thread_list(), sim.clock, self.only(2)), "update"), [])

    def test_high_priority_stays_ready_at_once_when_listed(self):
        sim = Sim(T0 + 600 * MIN)
        gh = gh_of([pr(1, sim.clock - 3 * MIN, "high"), pr(2, sim.clock - 2 * MIN, "low")])
        plans = sweep.plan(gh, sim.thread_list(), sim.clock, self.only(1, 2))
        self.assertEqual(plans[0]["actions"][0]["prs"], [1])

    def test_an_unlisted_high_priority_pr_stays_out(self):
        sim = Sim(T0 + 600 * MIN)
        gh = gh_of([pr(1, sim.clock - 3 * MIN, "high"), pr(2, sim.clock - 2 * MIN, "urgent")])
        plans = sweep.plan(gh, sim.thread_list(), sim.clock, self.only(1))
        self.assertEqual(plans[0]["actions"][0]["prs"], [1])
        root = sim.new_card([9])
        sim.tag(root, [9])
        gh["open"].append(pr(9, T0))
        self.assertEqual(actions(sweep.plan(gh, sim.thread_list(), sim.clock, self.only(7)), "update"), [])

    def test_an_unlisted_readopted_pr_does_not_join_a_live_card(self):
        sim = Sim(T0 + 600 * MIN)
        old = sim.new_card([139])
        sim.react(old, "done-2")  # a person ended the card with #139 open: it is re-adopted
        live = sim.new_card([7])
        sim.tag(live, [7])
        sim.clock += 48 * HOUR
        gh = gh_of([pr(7, T0), pr(139, T0), pr(150, sim.clock - 90 * MIN)])
        update = actions(sweep.plan(gh, sim.thread_list(), sim.clock, self.only(150)), "update")[0]
        self.assertEqual(update["prs"], [150])

    def skipped_log(self, sim, gh, *numbers):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            sweep.log_only_prs_skipped(self.only(*numbers), gh, sim.thread_list(), sim.clock)
        return buffer.getvalue()

    def test_a_listed_pr_that_is_placed_or_readopted_logs_why_it_opens_nothing(self):
        sim = Sim(T0 + 600 * MIN)
        old = sim.new_card([139])
        sim.tag(old, [139])
        sim.react(old, "done-2")  # a person ended the card with #139 open: it is re-adopted
        sim.clock += 48 * HOUR
        gh = gh_of([pr(139, T0)])
        self.assertEqual(sweep.plan(gh, sim.thread_list(), sim.clock, self.only(139)), [])
        self.assertIn("only-prs: #139 sits on a card a person ended; it never opens a card alone.",
                      self.skipped_log(sim, gh, 139))
        live = sim.new_card([7])
        sim.tag(live, [7])
        gh = gh_of([pr(7, T0), pr(139, T0)])
        log = self.skipped_log(sim, gh, 7)
        self.assertIn("only-prs: #7 is already on a card in this channel; it opens or joins nothing.", log)
        self.assertNotIn("person ended", self.skipped_log(sim, gh, 139))
        self.assertEqual(self.skipped_log(sim, gh_of([pr(1, T0)]), 1), "")

    def test_existing_members_are_untouched_and_the_end_still_works(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([1, 2])
        sim.tag(root, [1, 2])
        sim.clock += HOUR
        gh = gh_of([], {1: merged(sim.clock - 40 * MIN), 2: closed(sim.clock - 40 * MIN)})
        plans = sweep.plan(gh, sim.thread_list(), sim.clock, self.only(7))
        update = actions(plans, "update")[0]
        self.assertEqual(update["lines"], [sweep.line_closed(CFG, 2), sweep.line_merged(CFG, 1)])
        self.assertEqual(actions(plans, "end")[0]["command"], "done")
        self.assertEqual(plans, sim.plan(gh))

    def test_an_unplaced_pr_left_out_still_holds_the_end(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([1])
        sim.tag(root, [1])
        sim.clock += HOUR
        gh = gh_of([pr(9, sim.clock - 90 * MIN)], {1: merged(sim.clock - 40 * MIN)})
        self.assertEqual(actions(sweep.plan(gh, sim.thread_list(), sim.clock, self.only(5)), "end"), [])

    def test_empty_filter_is_the_same_as_none(self):
        sim = Sim(T0 + 600 * MIN)
        gh = gh_of([pr(1, sim.clock - 90 * MIN), pr(2, sim.clock - 80 * MIN)])
        plans = sweep.plan(gh, [], sim.clock, self.only())
        self.assertEqual(types(plans), ["open_card"])
        self.assertEqual(plans[0]["actions"][0]["prs"], [1, 2])
        self.assertEqual(plans, sweep.plan(gh, [], sim.clock, CFG))

    def test_tags_retries_and_the_watchdog_of_members_ignore_the_filter(self):
        sim = Sim(T0 + 600 * MIN)
        root = sim.new_card([1, 2, 3])
        sim.tag(root, [1, 3])
        sim.clock += 3 * HOUR
        sim.tag(root, [3], kind="retry")
        sim.clock += 3 * HOUR
        gh = gh_of([pr(n, T0) for n in (1, 2, 3)])
        plans = sweep.plan(gh, sim.thread_list(), sim.clock, self.only(9))
        self.assertEqual(plans, sim.plan(gh))
        self.assertEqual([a["prs"] for a in actions(plans, "tag")], [[1, 2]])  # the retry of 1, the pending 2
        self.assertEqual([(a["key"], a["prs"]) for a in actions(plans, "alert")], [("watchdog", [3])])

    def test_end_to_end_the_replan_keeps_the_filter(self):
        w = World()
        for n in (1, 2, 3):
            w.add_open(n, age_min=100 - n)
        code, outputs, log = w.run(ONLY_PRS="2")
        self.assertEqual((code, outputs["cards-opened"]), (0, "1"))
        texts = [t for _, t in w.posts]
        self.assertEqual(texts[0], sweep.first_message(CFG, [2]))
        tag = next(t for t in texts if t.startswith(f"<@{AGENT}> "))
        self.assertIn(url(2), tag)
        self.assertNotIn(url(1), tag)
        self.assertNotIn(url(3), tag)
        self.assertIn("only-prs: #2 (", log)
        for forbidden in ("SECRET", "<@", "PR #", SLACK_TOKEN, GH_TOKEN):
            self.assertNotIn(forbidden, log)
        # a second sweep with the input finds #2 on the card, and run() says so
        before = len(w.posts)
        code, outputs, log = w.run(ONLY_PRS="2")
        self.assertEqual((code, outputs["acted"], outputs["posts"]), (0, "false", "0"))
        self.assertEqual(w.posts[before:], [])  # no second hand-off of #2
        self.assertIn(
            "only-prs: #2 is already on a card in this channel; it opens or joins nothing.", log.splitlines()
        )
        for forbidden in ("SECRET", "<@", "PR #", SLACK_TOKEN, GH_TOKEN):
            self.assertNotIn(forbidden, log)
        # a later sweep without the input places the PRs that were left out
        w.sim.clock += 10 * MIN
        before = len(w.posts)
        code, outputs, _ = w.run()
        joined = "\n".join(t for _, t in w.posts[before:])
        self.assertIn(url(1), joined)
        self.assertIn(url(3), joined)

    def test_a_listed_number_that_is_not_open_logs_its_number_only(self):
        w = World()
        w.add_open(1)
        w.add_open(2, user=HUMAN)
        code, outputs, log = w.run(ONLY_PRS="1, 2, 99")
        self.assertEqual((code, outputs["cards-opened"]), (0, "1"))
        notice = (
            "::notice::only-prs: #{} is not an open Dependabot pull request of this repository; "
            "it opens or joins no card."
        )
        self.assertIn(notice.format(2), log)
        self.assertIn(notice.format(99), log)
        self.assertNotIn(notice.format(1), log)
        self.assertNotIn("SECRET", log)

    def test_dry_run_plans_only_the_listed_pr(self):
        w = World()
        for n in (1, 2):
            w.add_open(n)
        _, outputs, log = w.run(DRY_RUN="true", ONLY_PRS="2")
        self.assertIn("dry-run card=new open_card priority=medium prs=#2", log)
        self.assertNotIn("chat.postMessage", w.slack_methods)

    def test_no_input_no_log_line(self):
        w = World()
        w.add_open(1)
        _, _, log = w.run()
        self.assertNotIn("only-prs", log)


if __name__ == "__main__":
    unittest.main()
