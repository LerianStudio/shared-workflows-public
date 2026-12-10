#!/usr/bin/env python3
"""Report the expiry state of every entry in a Trivy ignore file.

Trivy drops an ignore entry once its expiry date passes and says nothing, so an
expired exemption is invisible until its finding comes back, and one whose
finding is gone stays in the file for good. This lists every entry with its
expiry date and how long ago it passed, so the caller can warn or block.

Reads both formats Trivy accepts:
  .trivyignore       one ID per line, optional `exp:YYYY-MM-DD`
  .trivyignore.yaml  sections of `- id: ...` items, optional `expired_at` (PyYAML)

Statuses:
  active    expires in the future
  expired   expired, fewer than GRACE_DAYS days ago (warning)
  overdue   expired GRACE_DAYS or more days ago, or an unreadable date
  no-ttl    no expiry date: the exemption never ends (informational)

Environment:
  IGNORE_FILE   path relative to the working directory; empty -> .trivyignore when present
  GRACE_DAYS    non-negative integer; empty or invalid -> 30
  APP_NAME      names the findings file
  NOW           ISO 8601 instant override (UTC if no zone), for tests only
  TODAY         YYYY-MM-DD override, for tests only: noon UTC of that day

Writes `key=value` lines for GITHUB_OUTPUT to stdout, annotations to stderr,
and never exits non-zero on findings: the caller's gate decides.
"""
import datetime
import json
import os
import re
import sys
import tempfile

DEFAULT_GRACE = 30
MAX_ANNOTATIONS = 50
YAML_SECTIONS = ("vulnerabilities", "misconfigurations", "secrets", "licenses")
# Accepted expiry forms. By policy the check accepts one canonical spelling, not
# everything Trivy's Go decoder happens to read: a plain `exp:YYYY-MM-DD`, and in
# YAML an unquoted, untagged `YYYY-MM-DD` or full RFC 3339 timestamp. Any other
# spelling is reported as an unreadable date (overdue), so it fails closed and is
# rewritten in the canonical form. Every expiry in the org already uses it.
CANONICAL_DATE_RE = re.compile(r"(?P<y>\d{4})-(?P<mo>\d{2})-(?P<d>\d{2})")
CANONICAL_TIMESTAMP_RE = re.compile(
    r"(?P<y>\d{4})-(?P<mo>\d{2})-(?P<d>\d{2})T(?P<h>\d{2}):(?P<mi>\d{2}):(?P<s>\d{2})(?:\.\d+)?"
    r"(?:Z|[+-](?P<zh>\d{2}):(?P<zm>\d{2}))")


def canonical_expiry(value, allow_timestamp):
    """(UTC calendar date, UTC instant) of a canonical expiry, or None for any other spelling.

    Trivy drops an entry once ExpiredAt.Before(now), so the instant decides whether
    it still applies: a date is midnight UTC, a timestamp the moment it names. The
    date is the UTC day the instant falls on, used to count days overdue. The
    instant is None only when converting it to UTC overflows (see below).
    """
    patterns = (CANONICAL_DATE_RE, CANONICAL_TIMESTAMP_RE) if allow_timestamp else (CANONICAL_DATE_RE,)
    for pattern in patterns:
        m = pattern.fullmatch(value)
        if not m:
            continue
        g = {k: int(v) for k, v in m.groupdict().items() if v is not None}
        if g.get("h", 0) > 23 or g.get("mi", 0) > 59 or g.get("s", 0) > 59:
            return None
        if g.get("zh", 0) > 23 or g.get("zm", 0) > 59:
            return None
        try:
            if "h" not in g:
                day = datetime.date(g["y"], g["mo"], g["d"])
                return day, datetime.datetime(day.year, day.month, day.day, tzinfo=datetime.timezone.utc)
            sign = -1 if "-" in value[19:] else 1
            offset = datetime.timedelta(minutes=sign * (g.get("zh", 0) * 60 + g.get("zm", 0)))
            instant = datetime.datetime(g["y"], g["mo"], g["d"], g["h"], g["mi"], g["s"],
                                        tzinfo=datetime.timezone(offset))
        except ValueError:
            return None
        try:
            utc = instant.astimezone(datetime.timezone.utc)
            return utc.date(), utc
        except OverflowError:
            # The UTC instant leaves years 1-9999 (a 9999-12-31 never-expires
            # sentinel with a negative offset, or year 1 with a positive one). At
            # those extremes the written day decides the same as the UTC one.
            return instant.date(), None
    return None


def annotate(level, message, title="", file="", line=0):
    """Emit a workflow command; data and properties escaped so an entry cannot inject one."""
    def data(s):
        return s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")

    def prop(s):
        return data(s).replace(":", "%3A").replace(",", "%2C")

    props = []
    if file:
        props.append(f"file={prop(file)}")
    if line:
        props.append(f"line={line}")
    if title:
        props.append(f"title={prop(title)}")
    sep = " " + ",".join(props) if props else ""
    print(f"::{level}{sep}::{data(message)}", file=sys.stderr)


def parse_plain(text):
    entries = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        # Trivy skips only lines that start with `#` and takes the first `exp:`
        # field anywhere on the line, comment text included.
        fields = line.split()
        exp = next((f[4:] for f in fields if f.startswith("exp:")), None)
        entries.append({"section": "", "id": fields[0], "expires": exp, "line": n, "strict": True})
    return entries


class YamlUnavailable(Exception):
    pass


def parse_yaml(text):
    """Trivy ignore YAML: top-level sections holding lists of mappings.

    Read with a real YAML parser, so every layout Trivy's decoder accepts
    (block or flow, comments, quoting, anchors) is read the same way. The node
    graph is used rather than loaded values: a scalar keeps its source text, so
    a date is checked as written, and each entry keeps its own line.
    """
    try:
        import yaml  # noqa: PLC0415 - PyYAML; the composite installs it when missing
    except ImportError as e:
        raise YamlUnavailable("PyYAML is not installed") from e

    class Loader(yaml.SafeLoader):
        """Records whether a tag was written on each scalar, which nodes lose."""

        def compose_scalar_node(self, anchor):
            event = self.peek_event()
            node = super().compose_scalar_node(anchor)
            node.written_tag = event.tag not in (None, "!")
            return node

    loader = Loader(text)
    try:
        root = loader.get_single_node()
    finally:
        loader.dispose()
    entries = []
    if not isinstance(root, yaml.MappingNode):
        return entries

    def pairs(node):
        """A mapping's pairs with `<<` merges resolved, explicit keys winning."""
        # The constructor's own merge logic, applied to the node graph in place.
        loader.flatten_mapping(node)
        return node.value

    def scalar(node):
        if isinstance(node, yaml.ScalarNode):
            # Only the core YAML null is "no value"; a custom tag ending in `:null`
            # is a written tag, so the expiry is non-canonical, not absent.
            return None if node.tag == "tag:yaml.org,2002:null" else node.value
        return None

    # One value per section, the last pair winning: an explicit section replaces
    # one inherited through `<<`, as Trivy's decoder sees it.
    sections = {scalar(k): v for k, v in pairs(root)}
    for section, value in sections.items():
        if section not in YAML_SECTIONS or not isinstance(value, yaml.SequenceNode):
            continue
        for item in value.value:
            if not isinstance(item, yaml.MappingNode):
                continue
            fields = {scalar(k): v for k, v in pairs(item)}
            eid = scalar(fields["id"]) if "id" in fields else None
            if not eid:
                continue
            exp_node = fields.get("expired_at")
            canonical = True
            if exp_node is None:
                exp = None
            elif isinstance(exp_node, yaml.ScalarNode):
                exp = scalar(exp_node)
                # Canonical only when unquoted and untagged (see CANONICAL_DATE_RE).
                canonical = exp_node.style is None and not exp_node.written_tag
            else:
                # A list or mapping where a date belongs is present but unreadable,
                # never "no expiry": classify() reports it invalid, so overdue.
                exp = "(a list)" if isinstance(exp_node, yaml.SequenceNode) else "(a mapping)"
            entries.append({"section": section, "id": eid, "expires": exp,
                            "line": item.start_mark.line + 1, "strict": False, "canonical": canonical})
    return entries


def cell(value):
    """One Markdown table cell: a single line, no pipe or backtick breaking out."""
    text = " ".join(str(value if value is not None else "").split())
    return text.replace("|", "\\|").replace("`", "'")


def grace_days(raw):
    raw = (raw or "").strip()
    if raw == "":
        return DEFAULT_GRACE
    if re.fullmatch(r"\d+", raw):
        return int(raw)
    annotate("warning", f"TRIVYIGNORE_TTL_GRACE_DAYS must be a non-negative whole number of days; "
             f"got an invalid value, using {DEFAULT_GRACE}.", title="Invalid grace period")
    return DEFAULT_GRACE


def classify(entry, now, grace):
    exp = entry["expires"]
    if exp is None:
        return "no-ttl", None
    # A real YAML null never gets here (scalar() returns None). Anything else is
    # read only in its canonical form: plain `exp:YYYY-MM-DD` (Trivy's own rule for
    # that format), or an unquoted, untagged YYYY-MM-DD / RFC 3339 YAML value.
    if entry.get("strict"):
        parsed = canonical_expiry(exp, allow_timestamp=False)
    elif entry.get("canonical", True):
        parsed = canonical_expiry(exp, allow_timestamp=True)
    else:
        parsed = None
    if parsed is None:
        return "invalid", None
    date, instant = parsed
    today = now.date()
    # Trivy stops honouring the entry once its instant is before now.
    still_applied = instant >= now if instant is not None else date > today
    if still_applied:
        return "active", None
    days = (today - date).days
    return ("overdue" if days >= grace else "expired"), days


def main():
    app = os.environ.get("APP_NAME") or "app"
    grace = grace_days(os.environ.get("GRACE_DAYS"))
    now_raw = os.environ.get("NOW", "").strip()
    today_raw = os.environ.get("TODAY", "").strip()
    if now_raw:
        now = datetime.datetime.fromisoformat(now_raw.replace("Z", "+00:00"))
        now = (now if now.tzinfo else now.replace(tzinfo=datetime.timezone.utc)).astimezone(datetime.timezone.utc)
    elif today_raw:
        day = datetime.date.fromisoformat(today_raw)
        now = datetime.datetime(day.year, day.month, day.day, 12, tzinfo=datetime.timezone.utc)
    else:
        now = datetime.datetime.now(datetime.timezone.utc)
    today = now.date()

    path = (os.environ.get("IGNORE_FILE") or "").strip()
    if not path and os.path.isfile(".trivyignore"):
        path = ".trivyignore"

    out_dir = tempfile.mkdtemp(prefix="trivyignore-ttl-", dir=os.environ.get("RUNNER_TEMP") or None)
    findings_file = os.path.join(out_dir, f"trivyignore-ttl-{app}.json")
    result = {"app": app, "file": path, "grace_days": grace, "today": today.isoformat(),
              "status": "checked", "entries": []}

    if not path:
        result["status"] = "no-file"
    elif not os.path.isfile(path):
        result["status"] = "missing"
        annotate("notice", f"Ignore file {path} not found; nothing to check.", title="trivyignore TTL")
    else:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        yaml_format = path.endswith((".yaml", ".yml"))
        try:
            entries = parse_yaml(text) if yaml_format else parse_plain(text)
        except Exception as e:  # noqa: BLE001 - any parse failure leaves no verdict
            entries = []
            result["status"] = "error"
            result["error"] = str(e).splitlines()[0][:300] if str(e) else type(e).__name__
            annotate("warning", f"Could not read {path}: {result['error']}. The TTL check did not run.",
                     title="trivyignore TTL")
        for e in entries:
            status, days = classify(e, now, grace)
            e["status"] = status if status != "invalid" else "overdue"
            e["invalid_date"] = status == "invalid"
            e["days_overdue"] = days
        result["entries"] = entries
        result["ttl_key"] = "expired_at" if yaml_format else "exp:"

    counts = {s: 0 for s in ("active", "expired", "overdue", "no-ttl")}
    for e in result["entries"]:
        counts[e["status"]] += 1
    result["counts"] = counts

    with open(findings_file, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)

    flagged = [e for e in result["entries"] if e["status"] in ("expired", "overdue")]
    flagged.sort(key=lambda e: -(e["days_overdue"] if e["days_overdue"] is not None else 10**6))
    for e in flagged[:MAX_ANNOTATIONS]:
        if e["invalid_date"]:
            msg = (f"{e['id']}: expiry '{e['expires']}' is not in the canonical form "
                   f"(YYYY-MM-DD); treated as overdue. Rewrite the date as YYYY-MM-DD.")
        else:
            msg = (f"{e['id']} expired on {e['expires']} ({e['days_overdue']} day(s) ago); Trivy no longer "
                   f"applies it. Fix the finding and remove the entry, or renew the date with a reason.")
        title = "Overdue trivyignore entry" if e["status"] == "overdue" else "Expired trivyignore entry"
        annotate("warning", msg, title=title, file=path, line=e["line"])

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and result["status"] == "checked":
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(f"### trivyignore TTL — `{app}`\n\n")
            fh.write(f"`{path}`: {counts['overdue']} overdue (expired {grace}+ days ago), "
                     f"{counts['expired']} expired within the grace period, {counts['active']} active, "
                     f"{counts['no-ttl']} without an expiry date.\n\n")
            if flagged:
                fh.write("| Entry | Expires | Days overdue | Status |\n|---|---|---|---|\n")
                for e in flagged:
                    eid = cell(e["id"])
                    days = "—" if e["days_overdue"] is None else str(e["days_overdue"])
                    fh.write(f"| `{eid}` | {cell(e['expires'])} | {days} | {e['status']} |\n")
                fh.write("\n")

    print(f"findings-file={findings_file}")
    print(f"checked-file={path if result['status'] == 'checked' else ''}")
    print(f"has-overdue={'true' if counts['overdue'] > 0 else 'false'}")
    print(f"overdue-count={counts['overdue']}")
    print(f"expired-count={counts['expired']}")
    print(f"no-ttl-count={counts['no-ttl']}")
    print(f"invalid-count={sum(1 for e in result['entries'] if e.get('invalid_date'))}")
    print(f"grace-days={grace}")


if __name__ == "__main__":
    main()
