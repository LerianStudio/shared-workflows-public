#!/usr/bin/env python3
"""Dependency denylist check for a pull request.

Fails a pull request that adds a denied dependency, or changes the version of
one, in any manifest or lock file it touches. A dependency the base already
pins is left alone: freezing a supplier must not break every repository that
uses it today. Removing one is always allowed.

The denylist is a comma-separated list of package globs, e.g.
`hashicorp/*,github.com/hashicorp/*`. A glob matches the name as the file
writes it, and also the name without a registry prefix (`github.com/`,
`docker.io/`, `registry.terraform.io/`, a leading `@`), so `hashicorp/*`
covers a Terraform provider, a Docker image, a Helm chart, a GitHub Action and
a Go module of the same owner. Matching is case-insensitive; `*` crosses `/`.

Reads only the GitHub API: the files the pull request changes, and the content
of each manifest at the merge base and at the head. No checkout.
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from fnmatch import fnmatchcase

# ------------------------------------------------------------------ denylist --


def parse_denylist(value):
    """Split the comma-separated denylist into lowercase globs (newlines tolerated)."""
    return [item.strip().lower() for item in re.split(r"[,\n]+", value or "") if item.strip()]


PREFIXES = (
    "registry.terraform.io/",
    "registry.opentofu.org/",
    "index.docker.io/",
    "docker.io/",
    "github.com/",
)


def candidates(name):
    """Every spelling of a dependency name a glob is matched against."""
    names = {name.lower()}
    changed = True
    while changed:
        changed = False
        for item in list(names):
            for prefix in PREFIXES:
                if item.startswith(prefix) and item[len(prefix):] not in names:
                    names.add(item[len(prefix):])
                    changed = True
            if item.startswith("library/") and item[len("library/"):] not in names:
                names.add(item[len("library/"):])
                changed = True
            if item.startswith("@") and item[1:] not in names:
                names.add(item[1:])
                changed = True
    return names


def denied_by(name, patterns):
    """The first glob the name matches, or None."""
    spellings = candidates(name)
    for pattern in patterns:
        if any(fnmatchcase(spelling, pattern) for spelling in spellings):
            return pattern
    return None


# ------------------------------------------------------------------- parsers --
# Each parser takes a file's text and returns {(ecosystem, name): {versions}}.
# A dependency written without a version gets the version "".


def add(deps, ecosystem, name, version):
    name = (name or "").strip().strip("\"'")
    if not name:
        return
    deps.setdefault((ecosystem, name), set()).add((version or "").strip().strip("\"'"))


def parse_go_mod(text):
    deps = {}
    in_require = False
    for raw in text.splitlines():
        line = raw.split("//", 1)[0].strip()
        if not line:
            continue
        if in_require:
            if line.startswith(")"):
                in_require = False
                continue
            parts = line.split()
            if len(parts) >= 2:
                add(deps, "go", parts[0], parts[1])
            continue
        if re.match(r"^require\s*\($", line):
            in_require = True
            continue
        match = re.match(r"^require\s+(\S+)\s+(\S+)", line)
        if match:
            add(deps, "go", match.group(1), match.group(2))
            continue
        # A replace points the build at another module: that one is what ships.
        match = re.search(r"=>\s*(\S+)\s+(v\S+)\s*$", line)
        if match:
            add(deps, "go", match.group(1), match.group(2))
    return deps


NPM_SECTIONS = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies", "resolutions")


def parse_package_json(text):
    deps = {}
    data = json.loads(text)
    if not isinstance(data, dict):
        return deps
    for section in NPM_SECTIONS:
        entries = data.get(section)
        if isinstance(entries, dict):
            for name, spec in entries.items():
                if isinstance(spec, str):
                    add(deps, "npm", name, spec)
                    # `"x": "npm:@scope/pkg@^1"` installs @scope/pkg under the alias x:
                    # record it with the range alone, as a direct dependency on it would be.
                    alias = npm_alias(spec)
                    if alias:
                        add(deps, "npm", *alias)
    return deps


def npm_alias(spec):
    """`npm:@scope/pkg@^1` -> (`@scope/pkg`, `^1`); None for any other spec. npm reads
    the protocol case-insensitively and defaults a missing range to `*`."""
    spec = spec.strip()
    if spec[:4].lower() != "npm:":
        return None
    target = spec[4:].strip()
    real = npm_spec_name(target)
    return real, target[len(real) + 1:] or "*"


def parse_package_lock(text):
    deps = {}
    data = json.loads(text)
    if not isinstance(data, dict):
        return deps
    packages = data.get("packages")
    if isinstance(packages, dict):
        for key, entry in packages.items():
            if not key or "node_modules/" not in key or not isinstance(entry, dict):
                continue
            version = str(entry.get("version", ""))
            add(deps, "npm", key.rsplit("node_modules/", 1)[1], version)
            # An aliased entry sits under the alias path and names the real package.
            if isinstance(entry.get("name"), str) and entry["name"]:
                add(deps, "npm", entry["name"], version)

    def walk(tree):
        for name, entry in (tree or {}).items():
            if isinstance(entry, dict):
                version = str(entry.get("version", ""))
                add(deps, "npm", name, version)
                # A lockfileVersion 1 alias keeps `npm:<pkg>@<version>` as its version.
                alias = npm_alias(version)
                if alias:
                    add(deps, "npm", *alias)
                walk(entry.get("dependencies"))

    if not isinstance(packages, dict):
        walk(data.get("dependencies"))
    return deps


def npm_spec_names(spec):
    """`name@npm:@scope/pkg@1` -> {`name`, `@scope/pkg`}: the alias and what it installs."""
    spec = spec.strip().strip("\"'")
    names = {npm_spec_name(spec)}
    marker = spec.lower().find("@npm:", 1)
    if marker > 0:
        names.add(npm_spec_name(spec[marker + len("@npm:"):]))
    return names


def npm_spec_name(spec):
    """`@scope/name@^1` -> `@scope/name`; `name@npm:other@1` -> `name`."""
    spec = spec.strip().strip("\"'")
    at = spec.find("@", 1)
    return spec[:at] if at > 0 else spec


def parse_yarn_lock(text):
    deps = {}
    names = []
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw[0].isspace() and raw.rstrip().endswith(":"):
            names = sorted({name for spec in raw.rstrip()[:-1].split(",") if spec.strip()
                            for name in npm_spec_names(spec)})
            continue
        match = re.match(r'^\s+version:?\s+"?([^"\s]+)"?', raw)
        if match and names:
            for name in names:
                add(deps, "npm", name, match.group(1))
            names = []
    return deps


def parse_pnpm_lock(text):
    deps = {}
    section = None
    for raw in text.splitlines():
        if raw and not raw[0].isspace():
            section = raw.rstrip(":").strip()
            continue
        if section not in ("packages", "snapshots"):
            continue
        match = re.match(r"^  ['\"]?/?(@?[^@'\"\s/][^@'\"\s]*)[@/](\d[^('\"\s:]*)", raw)
        if match:
            add(deps, "npm", match.group(1), match.group(2))
    return deps


def requirement_lines(text):
    """Logical lines, joined as pip's join_lines does: a line ending in `\\` runs on
    into the next with the backslash dropped; a comment line ends the run."""
    pending = []
    for raw in text.splitlines():
        if raw.endswith("\\") and not re.match(r"^\s*#", raw):
            pending.append(raw.strip("\\"))
            continue
        if pending:
            yield "".join(pending) + ("" if re.match(r"^\s*#", raw) else raw)
            pending = []
            if not re.match(r"^\s*#", raw):
                continue
        yield raw
    if pending:
        yield "".join(pending)


def parse_requirements(text):
    deps = {}
    for raw in requirement_lines(text):
        # pip's comment rule; one whitespace before `#` keeps the search linear.
        line = re.sub(r"(^|\s)#.*$", "", raw).strip()
        if not line or line.startswith("-"):
            continue
        match = re.match(r"^([A-Za-z0-9_.\-]+)(\[[^\]]*\])?\s*(.*)$", line)
        if not match:
            continue
        # Every specifier clause, sorted, or a direct reference's URL, so widening
        # `>=2,<3` or moving a git ref is a change. Pip options (`--hash=`), a
        # continuation `\`, parentheses and the marker after `;` are not the version.
        spec = match.group(3).split(";", 1)[0].strip()
        if spec.startswith("@"):
            version = (spec[1:].split() or [""])[0]
        else:
            clauses = re.findall(r"(===|==|~=|>=|<=|!=|>|<)\s*([^\s,;()\\]+)", spec.split(" --", 1)[0])
            version = ",".join(sorted(op + value for op, value in clauses))
        add(deps, "python", match.group(1).lower(), version)
    return deps


class UnreadableLock(Exception):
    """A lock file in any format other than the one `terraform init` writes."""


LOCK_HEADER = (
    '# This file is maintained automatically by "terraform init".',
    '# This file is maintained automatically by "tofu init".',
    "# Manual edits may be lost in future updates.",
)
LOCK_LINES = {
    "provider": re.compile(r'provider "([A-Za-z0-9._/-]+)" \{'),
    "version": re.compile(r'[ \t]*version[ \t]*=[ \t]*"([A-Za-z0-9.+-]+)"'),
    "constraints": re.compile(r'[ \t]*constraints[ \t]*=[ \t]*"[A-Za-z0-9.,<>=~!+ -]*"'),
    "hashes": re.compile(r"[ \t]*hashes[ \t]*=[ \t]*\["),
    "hash": re.compile(r'[ \t]*"[a-z0-9]+:[A-Za-z0-9+/=]+",'),
    "hashes_end": re.compile(r"[ \t]*\]"),
    "end": re.compile(r"\}"),
}


def read_lock(text):
    """[(address, version)] of a lock file in the exact format `terraform init` writes.

    Not an HCL parser on purpose: every line must be one Terraform writes, in the
    order it writes them, so no comment, heredoc, template, escape or extra block
    can make this reading differ from Terraform's. Anything else raises
    UnreadableLock, and the caller fails closed.
    """
    providers, state, address, versions = [], "out", None, []
    for number, raw in enumerate(text.split("\n"), 1):
        line = raw[:-1] if raw.endswith("\r") else raw
        kind = "blank" if not line.strip(" \t") else next(
            (name for name, pattern in LOCK_LINES.items() if pattern.fullmatch(line)), None
        )
        if kind is None and state == "out" and not providers and line in LOCK_HEADER:
            continue
        if state == "out" and kind == "provider":
            state, address, versions = "in", LOCK_LINES["provider"].fullmatch(line).group(1), []
        elif state == "in" and kind == "version":
            versions.append(LOCK_LINES["version"].fullmatch(line).group(1))
        elif state == "in" and kind == "hashes":
            state = "hashes"
        elif state == "hashes" and kind == "hash":
            pass
        elif state == "hashes" and kind == "hashes_end":
            state = "in"
        elif state == "in" and kind == "end":
            if len(versions) != 1:
                raise UnreadableLock(f"line {number}: provider {address} has {len(versions)} version lines")
            providers.append((address, versions[0]))
            state = "out"
        elif not (kind == "blank" or (state == "in" and kind == "constraints")):
            raise UnreadableLock(f"line {number} is not a line terraform init writes: {line[:80]!r}")
    if state != "out":
        raise UnreadableLock(f"provider {address} is not closed")
    return providers


def parse_terraform_lock(text):
    """Locked provider versions. A lock in any other format raises UnreadableLock."""
    deps = {}
    for address, version in read_lock(text):
        add(deps, "terraform", address, version)
    return deps


def hcl_blocks(text):
    """Direct text of every `{...}` block, nested blocks left out; strings skipped."""
    blocks, stack, i, quote = [], [], 0, False
    while i < len(text):
        char = text[i]
        if quote:
            if char == "\\":
                i += 2
                continue
            if char == '"':
                quote = False
            if stack:
                stack[-1].append(char)
        elif char == "#" or text.startswith("//", i):
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
            continue
        elif char == '"':
            quote = True
            if stack:
                stack[-1].append(char)
        elif char == "{":
            stack.append([])
        elif char == "}":
            if stack:
                blocks.append("".join(stack.pop()))
        elif stack:
            stack[-1].append(char)
        i += 1
    return blocks


def terraform_source(source):
    """Module or provider source -> (name, ref from the URL or "")."""
    source = re.sub(r"^git::", "", source)
    source = re.sub(r"^[a-z]+://", "", source)
    ref = ""
    if "?" in source:
        source, query = source.split("?", 1)
        ref = urllib.parse.parse_qs(query).get("ref", [""])[0]
    source = source.split("//", 1)[0]
    source = re.sub(r"\.git$", "", source)
    if source.startswith("git@"):
        source = source[len("git@"):].replace(":", "/", 1)
    return source, ref


def parse_terraform(text):
    deps = {}
    for block in hcl_blocks(text):
        source = re.search(r'\bsource\s*=\s*"([^"]+)"', block)
        if not source or source.group(1).startswith((".", "/")):
            continue
        name, ref = terraform_source(source.group(1))
        version = re.search(r'\bversion\s*=\s*"([^"]*)"', block)
        add(deps, "terraform", name, version.group(1) if version else ref)
    return deps


def image_ref(ref):
    """`registry/name:tag@sha256:x` -> (name, "tag@sha256:x")."""
    ref = ref.strip().strip("\"'")
    digest = ""
    if "@" in ref:
        ref, digest = ref.split("@", 1)
    tag = ""
    if ":" in ref.rsplit("/", 1)[-1]:
        ref, tag = ref.rsplit(":", 1)
    version = tag + ("@" + digest if digest else "")
    return ref, version


def parse_dockerfile(text):
    deps = {}
    stages = set()
    for raw in text.splitlines():
        match = re.match(r"^\s*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", raw, re.I)
        if not match:
            continue
        ref = match.group(1)
        if ref.lower() != "scratch" and ref.lower() not in stages and "$" not in ref:
            name, version = image_ref(ref)
            add(deps, "docker", name, version)
        if match.group(2):
            stages.add(match.group(2).lower())
    return deps


def yaml_groups(text):
    """Sibling `key: value` scalars of each YAML mapping, by indentation; no YAML library."""
    groups, stack = [], []
    for raw in text.splitlines():
        line = re.sub(r"\s#.*$", "", raw)
        match = re.match(r"^(\s*)(-\s+)?([A-Za-z0-9_.\-\"']+)\s*:(?:\s+(.*))?$", line)
        if not match:
            continue
        indent = len(match.group(1)) + len(match.group(2) or "")
        while stack and (stack[-1][0] > indent or (match.group(2) and stack[-1][0] == indent)):
            groups.append(stack.pop()[1])
        if not stack or stack[-1][0] < indent:
            stack.append((indent, {}))
        stack[-1][1][match.group(3).strip("\"'")] = (match.group(4) or "").strip().strip("\"'")
    groups.extend(group for _, group in stack)
    return groups


def image_key(key, value):
    """`image`, or a key that extends it (`imageK8S`, `imageConsulDataplane`, `imageName`)
    holding a reference. A suffixed key must look like one (a `/` or a `:`, no space), so
    `imagePullPolicy: IfNotPresent` or `image_tag: "1.18"` is not read as an image."""
    if not value:
        return False
    if key == "image":
        return True
    if not re.match(r"^image(?:[A-Z0-9_]|$)", key):
        return False
    return ("/" in value or ":" in value) and not re.search(r"\s", value)


def parse_yaml(text, filename):
    deps = {}
    base = os.path.basename(filename)
    actions = "/.github/workflows/" in "/" + filename or base in ("action.yml", "action.yaml")
    for group in yaml_groups(text):
        for key, image in group.items():
            if not image_key(key, image) or image.startswith(("{", "$")) or "${{" in image:
                continue
            name, version = image_ref(image)
            add(deps, "docker", name, version)
        repository = group.get("repository", "")
        if repository and "://" not in repository and ("tag" in group or "digest" in group):
            add(deps, "docker", repository, group.get("tag", "") + (
                "@" + group["digest"] if group.get("digest") else ""))
        if group.get("chart") and "${{" not in group["chart"]:
            add(deps, "helm", group["chart"], group.get("version", ""))
        if base == "Chart.yaml" and group.get("name") and "version" in group and "repository" in group:
            add(deps, "helm", group["name"], group["version"])
        uses = group.get("uses", "")
        if actions and uses and not uses.startswith("./") and "${{" not in uses:
            if uses.startswith("docker://"):
                name, version = image_ref(uses[len("docker://"):])
                add(deps, "docker", name, version)
            elif "@" in uses:
                name, version = uses.rsplit("@", 1)
                add(deps, "actions", name, version)
    return deps


def parser_for(filename):
    """The parser of a manifest or lock file, or None for any other file."""
    base = os.path.basename(filename)
    lower = base.lower()
    if base == "go.mod":
        return parse_go_mod
    if base == "package.json":
        return parse_package_json
    if base in ("package-lock.json", "npm-shrinkwrap.json"):
        return parse_package_lock
    if base == "yarn.lock":
        return parse_yarn_lock
    if base == "pnpm-lock.yaml":
        return parse_pnpm_lock
    if re.match(r"^requirements.*\.txt$", lower):
        return parse_requirements
    if base == ".terraform.lock.hcl":
        return parse_terraform_lock
    if lower.endswith(".tf"):
        return parse_terraform
    if lower.endswith(".dockerfile") or (
        lower.startswith(("dockerfile", "containerfile"))
        and not lower.endswith((".yml", ".yaml", ".md", ".dockerignore", ".json", ".txt"))
    ):
        return parse_dockerfile
    if lower.endswith((".yml", ".yaml")):
        return lambda text: parse_yaml(text, filename)
    return None


def parse(filename, text):
    """Dependencies of one file; an unreadable file has none, with a warning."""
    parser = parser_for(filename)
    if parser is None or text is None:
        return {}
    try:
        return parser(text)
    except (ValueError, TypeError) as err:
        print(f"::warning file={filename}::Could not parse {filename} ({err}); not checked.")
        return {}


# ---------------------------------------------------------------------- core --


def evaluate(changes, patterns):
    """Findings for the changed files.

    changes   [(filename, base_text or None, head_text or None[, base_filename])]
    patterns  lowercase globs from the denylist

    A finding is a denied dependency the head has at a version the base did not:
    added, or moved to another version. Removing one is never a finding. A renamed
    file's base is read under its previous name, so moving a file no parser reads
    into a manifest name brings in everything it holds.
    """
    findings = []
    for filename, base_text, head_text, *rest in changes:
        try:
            before = parse(rest[0] if rest else filename, base_text)
        except UnreadableLock:
            before = {}  # nothing in it is trusted, so everything in the head is new
        try:
            after = parse(filename, head_text)
        except UnreadableLock as err:
            # Not a warning: a lock this check cannot read the way Terraform does
            # could hold any provider, so it is a finding while the denylist is set.
            reason = str(err).replace("|", "\\|").replace("`", "'")
            findings.append({
                "file": filename, "ecosystem": "terraform", "name": "unreadable lock file",
                "pattern": "*", "before": [], "after": [reason],
            })
            continue
        for (ecosystem, name), versions in sorted(after.items()):
            pattern = denied_by(name, patterns)
            if pattern is None:
                continue
            old = before.get((ecosystem, name), set())
            new = versions - old
            if new:
                findings.append({
                    "file": filename, "ecosystem": ecosystem, "name": name, "pattern": pattern,
                    "before": sorted(old), "after": sorted(new),
                })
    return findings


def render(findings, dry_run=False):
    """Markdown for the PR validation comment: what is denied and the way through."""
    if not findings:
        return ""

    def versions(values):
        return ", ".join(f"`{v}`" if v else "_none_" for v in values) or "—"

    lines = []
    if dry_run:
        lines += ["> **DRY RUN** — findings are reported but the check does not fail", ""]
    lines += [
        "| Dependency | File | Before | After | Denied by |",
        "|------------|------|--------|-------|-----------|",
    ]
    for f in findings:
        name = f["name"].replace("|", "\\|")
        lines.append(
            f"| `{name}` ({f['ecosystem']}) | `{f['file']}` | {versions(f['before'])} "
            f"| {versions(f['after'])} | `{f['pattern']}` |"
        )
    if any(f["name"] == "unreadable lock file" for f in findings):
        lines += [
            "",
            ("A `.terraform.lock.hcl` must be exactly what `terraform init` writes: no comments beyond its "
             "header, no other blocks, no templates. Regenerate it with `terraform init` or "
             "`terraform providers lock`."),
        ]
    lines += [
        "",
        ("**How to fix:** keep the version the base branch pins, or drop the dependency. These packages are "
         "frozen by the `DEPENDENCY_DENYLIST` variable. If the update is intended, a maintainer removes the "
         "entry from that variable (organization or repository) and re-runs the workflow."),
    ]
    return "\n".join(lines)


# ----------------------------------------------------------------------- API --


class GitHub:
    def __init__(self, token, repo, api_url):
        self.token = token
        self.repo = repo
        self.api_url = api_url.rstrip("/")

    def request(self, path, params=None, raw=False):
        query = f"?{urllib.parse.urlencode(params)}" if params else ""
        request = urllib.request.Request(
            f"{self.api_url}/repos/{self.repo}/{path}{query}",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        # Three attempts: a dropped connection or a 5xx is the API, not a verdict.
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    body = response.read()
                    return body.decode("utf-8", "replace") if raw else json.loads(body)
            except urllib.error.HTTPError as err:
                if err.code == 404:
                    return None
                if err.code < 500 or attempt == 2:
                    raise
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                if attempt == 2:
                    raise
            time.sleep(2 ** attempt)
        return None

    def pull(self, number):
        return self.request(f"pulls/{number}") or {}

    def files(self, number, declared):
        """Every file of the pull request, or None when the API cannot list them all."""
        files, page = [], 1
        while True:
            batch = self.request(f"pulls/{number}/files", {"per_page": 100, "page": page}) or []
            files += batch
            if len(batch) < 100:
                break
            page += 1
        # The endpoint stops at 3,000 files: a verdict on part of them is no verdict.
        if declared is None or len(files) < declared:
            return None
        return files

    def merge_base(self, base_sha, head_sha):
        compare = self.request(f"compare/{base_sha}...{head_sha}", {"per_page": 1}) or {}
        return (compare.get("merge_base_commit") or {}).get("sha") or base_sha

    def content(self, path, ref):
        return self.request(f"contents/{urllib.parse.quote(path)}", {"ref": ref}, raw=True)


def collect_changes(gh, files, base, head):
    """(filename, base text, head text) for every changed file a parser reads."""
    changes = []
    for entry in files:
        filename = entry["filename"]
        if parser_for(filename) is None:
            continue
        status = entry.get("status")
        previous = entry.get("previous_filename") or filename
        base_text = None if status == "added" else gh.content(previous, base)
        head_text = None if status == "removed" else gh.content(filename, head)
        changes.append((filename, base_text, head_text, previous))
    return changes


def write_output(name, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    delimiter = f"EOF_{os.urandom(8).hex()}"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")


def main():
    env = os.environ
    patterns = parse_denylist(env.get("DENYLIST", ""))
    dry_run = env.get("DRY_RUN", "false") == "true"

    if not patterns:
        print("Dependency denylist is empty: nothing to check.")
        write_output("has-findings", "false")
        write_output("findings-markdown", "")
        return 0
    print("Denied: " + ", ".join(patterns))

    gh = GitHub(env["GH_TOKEN"], env["REPO"], env.get("GITHUB_API_URL", "https://api.github.com"))
    pull = gh.pull(env["PR_NUMBER"])
    base_sha = (pull.get("base") or {}).get("sha")
    head_sha = (pull.get("head") or {}).get("sha")
    if not base_sha or not head_sha:
        print("::error::Could not read the pull request's base and head commits.")
        return 1
    files = gh.files(env["PR_NUMBER"], pull.get("changed_files"))
    if files is None:
        message = ("The pull request has more files than the GitHub API lists (3,000), so its "
                   "dependencies could not all be checked. Split the pull request.")
        print("::error::" + message)
        write_output("has-findings", "true")
        write_output("findings-markdown", message)
        return 0 if dry_run else 1

    changes = collect_changes(gh, files, gh.merge_base(base_sha, head_sha), head_sha)
    print("Checked files: " + (", ".join(change[0] for change in changes) or "none"))
    findings = evaluate(changes, patterns)
    markdown = render(findings, dry_run)
    write_output("has-findings", "true" if findings else "false")
    write_output("findings-markdown", markdown)

    if not findings:
        print("✅ No denied dependency added or changed.")
        return 0
    print(markdown)
    summary = env.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("## Dependency Denylist\n\n" + markdown + "\n")
    if dry_run:
        print(f"::notice::DRY RUN — {len(findings)} denied dependency change(s) reported, not failing.")
        return 0
    print(f"::error::{len(findings)} denied dependency change(s). See the PR validation comment.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
