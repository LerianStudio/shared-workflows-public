#!/usr/bin/env python3
"""Every secrets reference in a pull-request workflow is gated off Dependabot.

Events a person triggers on a Dependabot pull request run with the full
Actions secrets (organization secrets included), and the run uses the pull
request's own copy of the workflow files, which may carry action pins
Dependabot bumped. So, in each workflow that runs on a pull request event, any
`${{ }}` expression that mentions the secrets context must be one of the gated
forms below, and `secrets: inherit` is not allowed. The context name is matched
case-insensitively, as GitHub does. run:/script: blocks count, because GitHub
interpolates `${{ }}` there. YAML comments count too, so a reference cannot sit
in a comment and later move into code unchecked.

The two Dependabot-gate forms are allowed in every in-scope file. The
self-routine form (`github.event_name != 'pull_request' &&
!startsWith(github.head_ref || github.ref_name, 'dependabot/') && secrets.X || ''`)
is allowed only in self-routine.yml. It empties secrets on every pull_request
run and on any run whose branch starts with dependabot/, a manual run started
with --ref dependabot/... included.
"""

import glob
import os
import re
import unittest

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
WORKFLOWS = os.path.join(ROOT, ".github", "workflows")
PR_EVENTS = {"pull_request", "pull_request_target", "pull_request_review", "pull_request_review_comment"}
ROUTINE_FILES = {"self-routine.yml"}

NAME = r"[A-Za-z_][A-Za-z0-9_]*"
DEPENDABOT = (
    r"github\.event\.pull_request\.user\.login != 'dependabot\[bot\]' && "
    r"!startsWith\(github\.head_ref \|\| github\.ref_name, 'dependabot/'\) && "
)
DEPENDABOT_GATES = [
    re.compile(DEPENDABOT + r"secrets\." + NAME + r" \|\| ''", re.IGNORECASE),
    re.compile(DEPENDABOT + r"secrets\." + NAME + r" \|\| github\.token", re.IGNORECASE),
]
ROUTINE_GATE = re.compile(
    r"github\.event_name != 'pull_request' && "
    r"!startsWith\(github\.head_ref \|\| github\.ref_name, 'dependabot/'\) && "
    r"secrets\." + NAME + r" \|\| ''",
    re.IGNORECASE,
)
EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
SECRETS_WORD = re.compile(r"\bsecrets\b", re.IGNORECASE)
INHERIT = re.compile(r"""^[ \t-]*secrets:[ \t]*["']?inherit\b""", re.MULTILINE | re.IGNORECASE)


def inherit_jobs(text):
    """Return the jobs whose parsed `secrets` value is the string inherit."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        return []
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, dict):
        return []
    return [
        name
        for name, job in jobs.items()
        if isinstance(job, dict) and isinstance(job.get("secrets"), str) and job["secrets"].strip().lower() == "inherit"
    ]


def violations(text, filename="self-pr-validation.yml"):
    """Return the offending expressions and `secrets: inherit` uses in text."""
    allowed = list(DEPENDABOT_GATES)
    if filename in ROUTINE_FILES:
        allowed.append(ROUTINE_GATE)
    bad = []
    for match in EXPRESSION.finditer(text):
        body = " ".join(match.group(1).split())
        if SECRETS_WORD.search(body) and not any(p.fullmatch(body) for p in allowed):
            line = text.count("\n", 0, match.start()) + 1
            bad.append((line, match.group(0)))
    for match in INHERIT.finditer(text):
        bad.append((text.count("\n", 0, match.start()) + 1, match.group(0).strip()))
    for name in inherit_jobs(text):
        bad.append((0, f"job {name}: secrets: inherit"))
    return bad


def runs_on_pull_request(path):
    with open(path, encoding="utf-8") as handle:
        doc = yaml.safe_load(handle)
    # PyYAML reads the key `on` as True.
    triggers = doc.get("on", doc.get(True)) if isinstance(doc, dict) else None
    if isinstance(triggers, str):
        names = {triggers}
    elif isinstance(triggers, list):
        names = set(triggers)
    elif isinstance(triggers, dict):
        names = set(triggers)
    else:
        names = set()
    return bool(names & PR_EVENTS)


def pull_request_workflows():
    paths = sorted(glob.glob(os.path.join(WORKFLOWS, "*.yml")) + glob.glob(os.path.join(WORKFLOWS, "*.yaml")))
    return [p for p in paths if runs_on_pull_request(p)]


class MatcherSelfCheck(unittest.TestCase):
    GATE = (
        "github.event.pull_request.user.login != 'dependabot[bot]' && "
        "!startsWith(github.head_ref || github.ref_name, 'dependabot/') && "
    )
    ROUTINE = "a: ${{ github.event_name != 'pull_request' && !startsWith(github.head_ref || github.ref_name, 'dependabot/') && secrets.X || '' }}"
    OLD_ROUTINE = "a: ${{ github.event_name != 'pull_request' && secrets.X || '' }}"

    def test_flags_bad_forms(self):
        bad = [
            "a: ${{ secrets.X }}",
            "a: ${{ SECRETS.X }}",
            "a: ${{ Secrets['X'] }}",
            "a: ${{ secrets['X'] }}",
            'a: ${{ secrets["X"] }}',
            "a: ${{ toJSON(secrets) }}",
            "a: ${{ fromJSON(toJSON(secrets)).X }}",
            "# ${{ secrets.X }}",
            "    secrets: inherit",
            "    secrets: Inherit",
            "    secrets: 'inherit'",
            "    secrets: \"inherit\"",
            "a: ${{ github.event.pull_request.user.login != 'dependabot[bot]' && secrets.X || '' }}",
            "a: ${{ github.event_name != 'pull_request' && secrets.X || github.token }}",
            "a: ${{ " + self.GATE + "secrets.X || secrets.Y }}",
        ]
        for text in bad:
            with self.subTest(text=text):
                self.assertTrue(violations(text))

    def test_flags_inherit_in_parsed_yaml(self):
        bad = [
            "jobs:\n  a:\n    uses: o/r/.github/workflows/w.yml@v1\n    secrets: \"inherit\"\n",
            "jobs:\n  a:\n    uses: o/r/.github/workflows/w.yml@v1\n    secrets: 'inherit'\n",
            "jobs:\n  a:\n    uses: o/r/.github/workflows/w.yml@v1\n    secrets: INHERIT\n",
            "jobs: {a: {uses: 'o/r/.github/workflows/w.yml@v1', secrets: inherit}}\n",
            "jobs: {a: {uses: 'o/r/.github/workflows/w.yml@v1', secrets: 'inherit'}}\n",
        ]
        for text in bad:
            with self.subTest(text=text):
                self.assertTrue(inherit_jobs(text))
                self.assertTrue(violations(text))

    def test_passes_allowed_forms(self):
        good = [
            "a: ${{ " + self.GATE + "secrets.X || '' }}",
            "a: ${{ " + self.GATE + "secrets.X || github.token }}",
            "a: ${{ " + self.GATE + "SECRETS.X || '' }}",
            "# prose may mention secrets.X without braces",
            "jobs:\n  a:\n    uses: o/r/.github/workflows/w.yml@v1\n    secrets:\n      X: y\n",
        ]
        for text in good:
            with self.subTest(text=text):
                self.assertFalse(violations(text))

    def test_routine_form_only_in_self_routine(self):
        self.assertFalse(violations(self.ROUTINE, "self-routine.yml"))
        self.assertTrue(violations(self.ROUTINE, "self-pr-validation.yml"))
        self.assertTrue(violations(self.ROUTINE, "other.yml"))
        gated = "a: ${{ " + self.GATE + "secrets.X || '' }}"
        self.assertFalse(violations(gated, "self-routine.yml"))
        # The form without the dependabot/ ref term is refused even there.
        self.assertTrue(violations(self.OLD_ROUTINE, "self-routine.yml"))
        # The new form with a fallback is refused in self-routine.yml.
        self.assertTrue(violations(self.ROUTINE.replace("|| '' }}", "|| github.token }}"), "self-routine.yml"))
        self.assertTrue(violations(self.ROUTINE.replace("|| '' }}", "|| secrets.Y }}"), "self-routine.yml"))
        # startsWith without the negation is refused.
        self.assertTrue(violations(self.ROUTINE.replace("!startsWith", "startsWith"), "self-routine.yml"))


class GateTest(unittest.TestCase):
    def test_scope_finds_the_pull_request_workflows(self):
        names = {os.path.basename(p) for p in pull_request_workflows()}
        self.assertIn("self-pr-validation.yml", names)

    def test_every_secrets_reference_is_gated(self):
        for path in pull_request_workflows():
            with self.subTest(workflow=os.path.basename(path)):
                with open(path, encoding="utf-8") as handle:
                    bad = violations(handle.read(), os.path.basename(path))
                self.assertEqual(bad, [], f"ungated secrets use in {os.path.relpath(path, ROOT)}")


if __name__ == "__main__":
    unittest.main()
