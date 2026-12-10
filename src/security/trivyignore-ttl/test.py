#!/usr/bin/env python3
"""Behavioural tests for `trivyignore-ttl/check.py`.

Runs the shipped script as the composite does, in a throwaway workspace, with
TODAY pinned so the expiry arithmetic is deterministic. No network, no token;
the YAML cases need PyYAML, as the composite does.

Usage: python3 -I src/security/trivyignore-ttl/test.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).resolve().parent / "check.py"
TODAY = "2026-12-08"


def run(files, ignore_file="", grace="30", today=TODAY, now=""):
    with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as tmp:
        for name, content in files.items():
            p = Path(ws) / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
        summary = Path(tmp) / "summary.md"
        env = {"PATH": os.environ["PATH"], "IGNORE_FILE": ignore_file, "GRACE_DAYS": grace,
               "APP_NAME": "svc", "TODAY": today, "NOW": now, "RUNNER_TEMP": tmp,
               "GITHUB_STEP_SUMMARY": str(summary)}
        proc = subprocess.run([sys.executable, "-I", str(CHECK)], cwd=ws, env=env,
                              capture_output=True, text=True, check=True)
        outputs = dict(line.split("=", 1) for line in proc.stdout.splitlines())
        data = json.loads(Path(outputs["findings-file"]).read_text())
        return outputs, data, proc.stderr, summary.read_text() if summary.exists() else ""


def by_id(data):
    return {e["id"]: e for e in data["entries"]}


PLAIN = """# accepted risks
CVE-2024-0001 exp:2026-12-20
CVE-2024-0002 exp:2026-12-01   # 7 days ago
CVE-2024-0003 exp:2026-10-01
CVE-2024-0004
GHSA-xxxx-yyyy-zzzz exp:2026-13-40
CVE-2024-0005 exp:2026-12-08
"""

YAML = """vulnerabilities:
  - id: CVE-2025-0001
    paths:
      - "go.mod"
    statement: no fix upstream
    expired_at: 2026-11-01
  - id: "CVE-2025-0002"
    expired_at: 2027-01-31
  - statement: id is not the first key
    id: CVE-2025-0003
  - {id: CVE-2025-0004, expired_at: 2026-12-05}
secrets:
  - id: generic-api-key
    paths:
    - docs/example.md
    expired_at: 2026-06-01T00:00:00Z
misconfigurations: []
"""


class Plain(unittest.TestCase):
    def setUp(self):
        self.out, self.data, self.err, self.summary = run({".trivyignore": PLAIN})

    def test_defaults_to_root_trivyignore(self):
        self.assertEqual(self.out["checked-file"], ".trivyignore")

    def test_exp_after_an_inline_comment_is_read(self):
        # Trivy takes the first `exp:` field anywhere on a line not starting with `#`.
        out, data, _, _ = run({".trivyignore": "CVE-2024-1 # accepted temporarily exp:2026-10-01\n"})
        self.assertEqual(by_id(data)["CVE-2024-1"]["status"], "overdue")
        self.assertEqual(out["has-overdue"], "true")

    def test_classification(self):
        e = by_id(self.data)
        self.assertEqual(e["CVE-2024-0001"]["status"], "active")
        self.assertEqual(e["CVE-2024-0002"]["status"], "expired")
        self.assertEqual(e["CVE-2024-0002"]["days_overdue"], 7)
        self.assertEqual(e["CVE-2024-0003"]["status"], "overdue")
        self.assertEqual(e["CVE-2024-0003"]["days_overdue"], 68)
        self.assertEqual(e["CVE-2024-0004"]["status"], "no-ttl")
        self.assertEqual(e["GHSA-xxxx-yyyy-zzzz"]["status"], "overdue")
        self.assertTrue(e["GHSA-xxxx-yyyy-zzzz"]["invalid_date"])

    def test_expiry_day_itself_counts_as_expired(self):
        # Trivy stops honouring the entry on its expiry date.
        self.assertEqual(by_id(self.data)["CVE-2024-0005"]["status"], "expired")

    def test_outputs(self):
        self.assertEqual(self.out["has-overdue"], "true")
        self.assertEqual(self.out["overdue-count"], "2")
        self.assertEqual(self.out["expired-count"], "2")
        self.assertEqual(self.out["no-ttl-count"], "1")

    def test_annotations_point_at_the_line(self):
        self.assertIn("::warning file=.trivyignore,line=4,title=Overdue trivyignore entry::CVE-2024-0003", self.err)
        self.assertIn("line=3,title=Expired trivyignore entry", self.err)

    def test_summary(self):
        self.assertIn("2 overdue", self.summary)
        self.assertIn("| `CVE-2024-0003` | 2026-10-01 | 68 | overdue |", self.summary)


class Yaml(unittest.TestCase):
    def setUp(self):
        self.out, self.data, _, _ = run({".config/.trivyignore.yaml": YAML},
                                        ignore_file=".config/.trivyignore.yaml")

    def test_entries_and_sections(self):
        e = by_id(self.data)
        self.assertEqual(set(e), {"CVE-2025-0001", "CVE-2025-0002", "CVE-2025-0003",
                                  "CVE-2025-0004", "generic-api-key"})
        self.assertEqual(e["generic-api-key"]["section"], "secrets")

    def test_classification(self):
        e = by_id(self.data)
        self.assertEqual(e["CVE-2025-0001"]["status"], "overdue")
        self.assertEqual(e["CVE-2025-0002"]["status"], "active")
        self.assertEqual(e["CVE-2025-0003"]["status"], "no-ttl")
        self.assertEqual(e["CVE-2025-0004"]["status"], "expired")
        self.assertEqual(e["generic-api-key"]["status"], "overdue")
        self.assertEqual(self.data["ttl_key"], "expired_at")


class Grace(unittest.TestCase):
    def test_zero_grace_makes_every_expired_entry_overdue(self):
        out, data, _, _ = run({".trivyignore": PLAIN}, grace="0")
        self.assertEqual(out["expired-count"], "0")
        self.assertEqual(out["overdue-count"], "4")

    def test_boundary(self):
        # 7 days ago with grace 7 is overdue; grace 8 keeps it a warning.
        self.assertEqual(by_id(run({".trivyignore": PLAIN}, grace="7")[1])["CVE-2024-0002"]["status"], "overdue")
        self.assertEqual(by_id(run({".trivyignore": PLAIN}, grace="8")[1])["CVE-2024-0002"]["status"], "expired")

    def test_empty_and_invalid_fall_back_to_30(self):
        self.assertEqual(run({".trivyignore": PLAIN}, grace="")[0]["grace-days"], "30")
        out, _, err, _ = run({".trivyignore": PLAIN}, grace="thirty")
        self.assertEqual(out["grace-days"], "30")
        self.assertIn("title=Invalid grace period", err)


class NoFile(unittest.TestCase):
    def test_no_file_is_not_an_error(self):
        out, data, err, _ = run({})
        self.assertEqual(data["status"], "no-file")
        self.assertEqual(out["checked-file"], "")
        self.assertEqual(out["has-overdue"], "false")
        self.assertEqual(err, "")

    def test_named_file_missing(self):
        out, data, err, _ = run({}, ignore_file=".trivyignore.yaml")
        self.assertEqual(data["status"], "missing")
        self.assertEqual(out["has-overdue"], "false")
        self.assertIn("::notice", err)

    def test_named_file_wins_over_default(self):
        out, _, _, _ = run({".trivyignore": PLAIN, "other.yaml": YAML}, ignore_file="other.yaml")
        self.assertEqual(out["checked-file"], "other.yaml")


class Layouts(unittest.TestCase):
    """Valid YAML layouts Trivy's decoder accepts, and plain tokens it rejects."""

    def entries(self, yaml_text):
        return by_id(run({"i.yaml": yaml_text}, ignore_file="i.yaml")[1])

    def test_single_line_flow_list(self):
        e = self.entries("vulnerabilities: [{id: X, expired_at: 2026-10-01}, {id: 'Y'}]\n")
        self.assertEqual(e["X"]["status"], "overdue")
        self.assertEqual(e["Y"]["status"], "no-ttl")

    def test_multi_line_flow_list_keeps_each_line_then_block_section(self):
        e = self.entries("vulnerabilities: [\n  {id: X, expired_at: 2026-10-01}, # why\n"
                         "  {id: Z, paths: [a, b]}\n]\nsecrets:\n- id: S\n  expired_at: 2026-01-01\n")
        self.assertEqual((e["X"]["status"], e["X"]["line"]), ("overdue", 2))
        self.assertEqual((e["Z"]["status"], e["Z"]["line"]), ("no-ttl", 3))
        self.assertEqual((e["S"]["section"], e["S"]["status"]), ("secrets", "overdue"))

    def test_flow_list_opening_on_the_next_line(self):
        e = self.entries("vulnerabilities:\n  [{id: X, expired_at: 2026-10-01}]\n")
        self.assertEqual(e["X"]["status"], "overdue")

    def test_comment_after_a_block_item_flow_mapping(self):
        e = self.entries("vulnerabilities:\n  - {id: X, expired_at: 2026-10-01} # accepted\n")
        self.assertEqual(e["X"]["status"], "overdue")

    def test_apostrophe_and_escaped_quote_in_flow_scalars(self):
        e = self.entries('vulnerabilities: [{id: X, statement: it\'s fine, expired_at: 2026-10-01},'
                         ' {id: Y, statement: "say \\"no\\"", expired_at: 2026-10-01}]\n')
        self.assertEqual(e["X"]["status"], "overdue")
        self.assertEqual(e["Y"]["status"], "overdue")

    def test_keys_aligned_past_dash_plus_two(self):
        e = self.entries("vulnerabilities:\n-   id: X\n    expired_at: 2026-10-01\n")
        self.assertEqual(e["X"]["status"], "overdue")

    def test_keys_starting_on_the_line_after_the_dash(self):
        e = self.entries("vulnerabilities:\n  -\n    id: X\n    expired_at: 2026-10-01\n")
        self.assertEqual(e["X"]["status"], "overdue")

    def test_rfc3339_timestamp_and_null(self):
        e = self.entries("vulnerabilities:\n  - id: X\n    expired_at: 2027-03-01T10:00:00Z\n"
                         "  - id: N\n    expired_at:\n")
        self.assertEqual(e["X"]["status"], "active")
        self.assertEqual(e["N"]["status"], "no-ttl")

    def test_yaml_merge_fields(self):
        text = ("base: &old {expired_at: 2026-10-01}\n"
                "ident: &ident {id: INHERITED, expired_at: 2026-09-01}\n"
                "vulnerabilities:\n"
                "  - <<: *old\n    id: MERGED-DATE\n"
                "  - <<: *ident\n"
                "  - <<: *old\n    id: OWN-DATE\n    expired_at: 2027-01-31\n"
                "shared: &secrets\n  secrets:\n    - id: MERGED-SECTION\n      expired_at: 2026-10-01\n"
                "<<: *secrets\n")
        out, data, _, _ = run({"i.yaml": text}, ignore_file="i.yaml")
        e = by_id(data)
        self.assertEqual(e["MERGED-DATE"]["status"], "overdue")
        self.assertEqual(e["INHERITED"]["status"], "overdue")
        self.assertEqual(e["OWN-DATE"]["status"], "active")  # an explicit key wins over the merge
        self.assertEqual(e["MERGED-SECTION"]["section"], "secrets")
        self.assertEqual(out["has-overdue"], "true")
        self.assertEqual(out["overdue-count"], "3")

    def test_shadowed_section_is_not_checked(self):
        text = ("old: &old\n  vulnerabilities:\n    - id: GONE\n      expired_at: 2026-10-01\n"
                "<<: *old\nvulnerabilities: []\n")
        out, data, _, _ = run({"i.yaml": text}, ignore_file="i.yaml")
        self.assertEqual(data["entries"], [])
        self.assertEqual((out["has-overdue"], out["overdue-count"]), ("false", "0"))

    def test_collection_expiry_is_invalid(self):
        out, data, _, _ = run({"i.yaml": "vulnerabilities:\n  - id: SEQ\n    expired_at: [2027-01-01]\n"
                                         "  - id: MAP\n    expired_at: {date: 2027-01-01}\n"
                                         "  - id: NOEXP\n    expired_at: null\n"}, ignore_file="i.yaml")
        e = by_id(data)
        for eid in ("SEQ", "MAP"):
            self.assertEqual(e[eid]["status"], "overdue")
            self.assertTrue(e[eid]["invalid_date"])
        self.assertEqual(e["NOEXP"]["status"], "no-ttl")
        # Named without angle brackets, which Markdown would drop as an unknown tag.
        self.assertEqual((e["SEQ"]["expires"], e["MAP"]["expires"]), ("(a list)", "(a mapping)"))
        self.assertEqual(out["has-overdue"], "true")

    def test_offset_timestamp_is_dated_by_its_utc_instant(self):
        # Trivy compares the instant: NEG is 2026-12-09T03:00Z, POS 2026-12-08T23:00Z.
        text = ("vulnerabilities:\n"
                "  - id: NEG\n    expired_at: 2026-12-08T22:00:00-05:00\n"
                "  - id: POS\n    expired_at: 2026-12-09T01:00:00+02:00\n")
        _, data, _, _ = run({"i.yaml": text}, ignore_file="i.yaml", grace="0", now="2026-12-08T23:30:00Z")
        e = by_id(data)
        self.assertEqual(e["NEG"]["status"], "active")
        self.assertEqual((e["POS"]["status"], e["POS"]["days_overdue"]), ("overdue", 0))

    def test_same_day_timestamp_applies_until_its_instant(self):
        # An entry Trivy still applies later today is not expired yet, even with grace 0.
        text = "vulnerabilities:\n  - id: LATER\n    expired_at: 2026-12-09T23:00:00Z\n"
        before, d1, _, _ = run({"i.yaml": text}, ignore_file="i.yaml", grace="0", now="2026-12-09T10:00:00Z")
        self.assertEqual((by_id(d1)["LATER"]["status"], before["has-overdue"]), ("active", "false"))
        after, d2, _, _ = run({"i.yaml": text}, ignore_file="i.yaml", grace="0", now="2026-12-09T23:00:01Z")
        self.assertEqual((by_id(d2)["LATER"]["status"], after["has-overdue"]), ("overdue", "true"))

    def test_a_date_expires_at_midnight_utc(self):
        text = "CVE-1 exp:2026-12-09\n"
        _, d, _, _ = run({".trivyignore": text}, grace="0", now="2026-12-08T23:59:59Z")
        self.assertEqual(by_id(d)["CVE-1"]["status"], "active")
        _, d, _, _ = run({".trivyignore": text}, grace="0", now="2026-12-09T00:00:01Z")
        self.assertEqual(by_id(d)["CVE-1"]["status"], "overdue")

    def test_custom_null_tag_is_not_a_missing_expiry(self):
        out, data, _, _ = run({"i.yaml": "vulnerabilities:\n"
                                         "  - id: CUSTOM\n    expired_at: !<tag:example.com,2000:null> 2026-01-01T00:00:00Z\n"
                                         "  - id: SHORT\n    expired_at: !x:null 2026-01-01T00:00:00Z\n"
                                         "  - id: CORE\n    expired_at: !!null\n"},
                              ignore_file="i.yaml")
        e = by_id(data)
        for eid in ("CUSTOM", "SHORT"):
            self.assertEqual((e[eid]["status"], e[eid]["invalid_date"]), ("overdue", True), eid)
        self.assertEqual(e["CORE"]["status"], "no-ttl")
        self.assertEqual(out["has-overdue"], "true")

    def test_offset_overflow_keeps_the_verdict(self):
        out, data, _, _ = run({"i.yaml": "vulnerabilities:\n"
                                         "  - id: OLD\n    expired_at: 2026-01-01\n"
                                         "  - id: EDGE\n    expired_at: 0001-01-01T00:00:00+01:00\n"
                                         "  - id: NEVER\n    expired_at: 9999-12-31T23:59:59-03:00\n"},
                              ignore_file="i.yaml")
        e = by_id(data)
        self.assertEqual((e["OLD"]["status"], e["EDGE"]["status"], e["NEVER"]["status"]),
                         ("overdue", "overdue", "active"))
        self.assertEqual((out["has-overdue"], out["overdue-count"]), ("true", "2"))

    def test_only_the_canonical_spelling_is_read(self):
        # Policy: unquoted, untagged YYYY-MM-DD or full RFC 3339. Every other
        # spelling is an unreadable date, even one Trivy's Go decoder would read.
        values = {
            "DATE": ("2027-01-31", "active"),
            "RFC3339-Z": ("2027-01-31T10:00:00Z", "active"),
            "RFC3339-OFFSET-FRAC": ("2027-01-31T10:00:00.5+02:00", "active"),
            "QUOTED": ('"2027-01-31"', "overdue"),
            "QUOTED-RFC3339": ('"2027-01-31T10:00:00Z"', "overdue"),
            "TAG-STR": ("!!str 2027-01-31", "overdue"),
            "TAG-TS": ('!!timestamp "2027-01-31"', "overdue"),
            "BLOCK": ("|-\n      2027-01-31", "overdue"),
            "SHORT": ("2027-1-5", "overdue"),
            "SPACED": ("2027-01-31 10:00:00", "overdue"),
            "T-NO-ZONE": ("2027-01-31T10:00:00", "overdue"),
            "ONE-DIGIT-HOUR": ("2027-01-31T1:00:00Z", "overdue"),
            "TRAILING": ("2027-01-31x", "overdue"),
            "QUOTED-NULL": ('"null"', "overdue"),
            "BAD-DAY": ("2027-02-30", "overdue"),
            "BAD-CLOCK": ("2027-01-31T99:00:00Z", "overdue"),
        }
        text = "vulnerabilities:\n" + "".join(f"  - id: {k}\n    expired_at: {v}\n" for k, (v, _) in values.items())
        out, data, _, _ = run({"i.yaml": text}, ignore_file="i.yaml")
        e = by_id(data)
        for eid, (_, status) in values.items():
            self.assertEqual(e[eid]["status"], status, eid)
            self.assertEqual(e[eid]["invalid_date"], status == "overdue", eid)
        self.assertEqual(out["overdue-count"], str(sum(1 for _, st in values.values() if st == "overdue")))
        self.assertEqual(out["invalid-count"], out["overdue-count"])

    def test_plain_token_trivy_cannot_parse_is_overdue(self):
        e = by_id(run({".trivyignore": "CVE-1 exp:2026-12-31oops\nCVE-2 exp:\n"})[1])
        for eid in ("CVE-1", "CVE-2"):
            self.assertEqual(e[eid]["status"], "overdue")
            self.assertTrue(e[eid]["invalid_date"])


class Unreadable(unittest.TestCase):
    def test_invalid_yaml_is_an_error_not_clean(self):
        out, data, err, _ = run({"i.yaml": "vulnerabilities: [\n  {id: X\n"}, ignore_file="i.yaml")
        self.assertEqual(data["status"], "error")
        self.assertEqual(out["has-overdue"], "false")
        self.assertIn("title=trivyignore TTL::Could not read i.yaml", err)

    def test_without_pyyaml_the_yaml_file_is_an_error(self):
        with tempfile.TemporaryDirectory() as shim, tempfile.TemporaryDirectory() as ws:
            Path(shim, "yaml.py").write_text("raise ImportError('no yaml here')\n")
            Path(ws, "i.yaml").write_text("vulnerabilities:\n  - id: X\n    expired_at: 2026-10-01\n")
            env = {"PATH": os.environ["PATH"], "IGNORE_FILE": "i.yaml", "APP_NAME": "svc",
                   "TODAY": TODAY, "RUNNER_TEMP": ws, "PYTHONPATH": shim}
            proc = subprocess.run([sys.executable, str(CHECK)], cwd=ws, env=env,
                                  capture_output=True, text=True, check=True)
            outputs = dict(line.split("=", 1) for line in proc.stdout.splitlines())
            data = json.loads(Path(outputs["findings-file"]).read_text())
            self.assertEqual(data["status"], "error")
            self.assertIn("PyYAML is not installed", data["error"])
            self.assertEqual(outputs["has-overdue"], "false")


class Injection(unittest.TestCase):
    def test_yaml_summary_cells_are_single_line(self):
        text = 'vulnerabilities:\n  - id: "CVE-1\\nsecond | line"\n    expired_at: 2026-10-01\n'
        _, _, _, summary = run({"i.yaml": text}, ignore_file="i.yaml")
        rows = [l for l in summary.splitlines() if l.startswith("| `")]
        self.assertEqual(rows, ["| `CVE-1 second \\| line` | 2026-10-01 | 68 | overdue |"])

    def test_entry_cannot_forge_a_workflow_command(self):
        _, _, err, _ = run({".trivyignore": "CVE-1%0A::error::forged exp:2020-01-01\n"})
        self.assertNotIn("\n::error::forged", err)
        self.assertIn("CVE-1%250A", err)


if __name__ == "__main__":
    unittest.main(verbosity=1)
