<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>dependency-denylist</h1></td>
  </tr>
</table>

Fails a pull request that adds a denied dependency, or changes the version of one, in a manifest or lock file it touches.

It exists to freeze a supplier fast. When a supplier is compromised (a stolen release-signing key, a hijacked package), its next release can arrive with a valid signature. Put the supplier in the `DEPENDENCY_DENYLIST` organization variable, and every repository that runs `pr-validation.yml` stops taking new versions of it on its next pull request. A dependency the base already pins keeps working: the check blocks changes, not presence.

It reads only the GitHub API: the files the pull request changes, and the content of each manifest at the merge base and at the head. No checkout. A pull request above the 3,000 files the API lists fails closed.

## Denylist format

A comma-separated list of package globs:

```text
hashicorp/*,github.com/hashicorp/*,left-pad
```

- A glob matches the name as the file writes it, and also the name without a registry prefix: `registry.terraform.io/`, `registry.opentofu.org/`, `docker.io/`, `index.docker.io/`, `library/`, `github.com/`, a leading `@`. `hashicorp/*` therefore matches `hashicorp/aws`, `registry.terraform.io/hashicorp/aws`, `hashicorp/vault`, `hashicorp/setup-terraform` and `github.com/hashicorp/vault/api`.
- Case-insensitive. `*` crosses `/`. Spaces and empty entries are ignored.
- An empty list checks nothing and reports no findings.

## What it reads

| File | Dependencies |
|------|--------------|
| `go.mod` | `require` lines and the target of `replace` |
| `package.json` | `dependencies`, `devDependencies`, `peerDependencies`, `optionalDependencies`, `resolutions` |
| `package-lock.json`, `npm-shrinkwrap.json`, `yarn.lock`, `pnpm-lock.yaml` | Resolved npm versions; an npm alias (`npm:<pkg>@<range>`, a lock entry's `name`) counts as the package it installs |
| `requirements*.txt` | Python packages with their whole specifier set, or a direct reference's URL |
| `*.tf` | `required_providers` entries and `module` sources (registry and git), with `version` or `?ref=` |
| `.terraform.lock.hcl` | Locked provider versions, read only in the exact format `terraform init` (or `tofu init`) writes. A lock in any other format (comments past the header, other blocks, templates, escapes) is a finding, since no reading short of Terraform's own can be trusted not to miss a provider in it |
| `Dockerfile*`, `Containerfile*`, `*.dockerfile` (not `.yml`, `.yaml`, `.md`, `.json`, `.txt` or `.dockerignore`) | `FROM` images, build stages excluded |
| `*.yml`, `*.yaml` | `image:`, a key that extends it with an image reference (`imageK8S:`, `imageConsulDataplane:`, `imageName:`), and `repository:` + `tag:` (Compose, Kubernetes, Helm values), `chart:` + `version:` (Helmfile), `Chart.yaml` dependencies, and `uses:` in workflows and `action.yml` |

A file that does not parse is skipped with a warning. Any other file is ignored.

## Verdict

| Change | Result |
|--------|--------|
| A denied dependency is added | ❌ finding |
| A denied dependency's version changes (constraint, tag, digest, ref, lock version) | ❌ finding |
| A denied dependency keeps the version the base pins | ✅ passes |
| A denied dependency is removed | ✅ passes |
| A changed `.terraform.lock.hcl` is not in the format `terraform init` writes | ❌ finding |
| No denied dependency in the changed files | ✅ passes |

## Inputs

| Input | Description | Required | Default |
|-------|-------------|----------|---------|
| `github-token` | GitHub token with contents read and pull-requests read permission | Yes | |
| `denylist` | Comma-separated package globs. Empty checks nothing | No | `''` |
| `dry-run` | When true, report findings without failing the check | No | `false` |

## Outputs

| Output | Description |
|--------|-------------|
| `has-findings` | `true` when a denied dependency was added or changed |
| `findings-markdown` | The denied changes and the way through, for the PR validation comment. Empty when there is none |

## Usage as composite step

```yaml
jobs:
  denylist:
    runs-on: ${{ vars.GENERAL_RUNNERS || vars.FALLBACK_RUNNERS }}
    permissions:
      contents: read
      pull-requests: read
    steps:
      - name: Check denied dependencies
        uses: LerianStudio/shared-workflows-public/src/validate/dependency-denylist@tier-1
        with:
          github-token: ${{ github.token }}
          denylist: ${{ vars.DEPENDENCY_DENYLIST }}
```

## Usage through its reusable workflow

`pr-validation.yml` runs it in a `Dependency Denylist` job whenever `vars.DEPENDENCY_DENYLIST` is set, and Blocking Checks enforces the outcome. The `go-pr-validation.yml` umbrella calls `pr-validation.yml`, so its callers get it with no change:

```yaml
jobs:
  validate:
    uses: LerianStudio/shared-workflows-public/.github/workflows/go-pr-validation.yml@tier-1
    secrets: inherit
```

Set the variable once for the organization (`Settings → Secrets and variables → Actions → Variables`), or per repository to override it there.

## Required permissions

```yaml
permissions:
  contents: read
  pull-requests: read
```

## Limits

- It sees only files the pull request changes. It does not stop `terraform init -upgrade`, a local install, an unpinned `latest` image or a version range resolved at build time. Keep lock files committed.
- A denied package reached only through a transitive dependency is caught when a lock file that lists it changes (`package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `.terraform.lock.hcl`), not through `go.sum`.
- The YAML reader is line-based: an image or chart written in flow style (`{image: x}`), through an anchor or alias, under a key other than `image` that does not start with `image` plus a capital, a digit or `_` (`image-k8s`, `imagename`), as a bare name with no `/` or `:` under such a key (`imageName: vault`), or built from a template is not read.

## Tests

```bash
python3 src/validate/dependency-denylist/test.py
python3 tests/dependency-denylist/test_wiring.py
```
