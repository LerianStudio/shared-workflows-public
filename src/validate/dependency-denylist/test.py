#!/usr/bin/env python3
"""Tests for check.py: the denylist, the parsers and the verdict, without the API."""

import importlib.util
import os
import unittest

spec = importlib.util.spec_from_file_location(
    "check", os.path.join(os.path.dirname(os.path.abspath(__file__)), "check.py")
)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

HASHICORP = check.parse_denylist("hashicorp/*, github.com/hashicorp/*")


def names(deps):
    return {(eco, name): sorted(versions) for (eco, name), versions in deps.items()}


class DenylistTest(unittest.TestCase):
    def test_comma_separated_trimmed_lowercase(self):
        self.assertEqual(check.parse_denylist(" HashiCorp/* ,lodash,, "), ["hashicorp/*", "lodash"])
        self.assertEqual(check.parse_denylist(""), [])

    def test_prefixes_are_optional(self):
        patterns = check.parse_denylist("hashicorp/*")
        for name in ("hashicorp/aws", "registry.terraform.io/hashicorp/aws", "github.com/hashicorp/vault/api",
                     "docker.io/hashicorp/vault", "HashiCorp/Vault"):
            with self.subTest(name=name):
                self.assertEqual(check.denied_by(name, patterns), "hashicorp/*")

    def test_scoped_npm_and_plain_names(self):
        patterns = check.parse_denylist("@evil/*,left-pad")
        self.assertEqual(check.denied_by("@evil/pkg", patterns), "@evil/*")
        self.assertEqual(check.denied_by("left-pad", patterns), "left-pad")
        self.assertIsNone(check.denied_by("left-pad-2", patterns))

    def test_no_partial_owner_match(self):
        self.assertIsNone(check.denied_by("hashicorpx/aws", HASHICORP))
        self.assertIsNone(check.denied_by("integrations/github", HASHICORP))


class ParserTest(unittest.TestCase):
    def test_go_mod(self):
        text = """module example.com/x

go 1.24

require github.com/hashicorp/vault/api v1.16.0

require (
\tgithub.com/hashicorp/go-retryablehttp v0.7.7 // indirect
\tgithub.com/stretchr/testify v1.10.0
)

replace github.com/a/b => github.com/hashicorp/fork v1.0.0
"""
        deps = names(check.parse_go_mod(text))
        self.assertEqual(deps[("go", "github.com/hashicorp/vault/api")], ["v1.16.0"])
        self.assertEqual(deps[("go", "github.com/hashicorp/go-retryablehttp")], ["v0.7.7"])
        self.assertEqual(deps[("go", "github.com/hashicorp/fork")], ["v1.0.0"])
        self.assertIn(("go", "github.com/stretchr/testify"), deps)

    def test_terraform_required_providers_and_modules(self):
        text = '''
terraform {
  required_version = ">= 1.6.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    proxmox = { source = "bpg/proxmox", version = "0.66.1" }
  }
}

module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "5.8.1"
}

module "local" {
  source = "./modules/x"
}

module "git" {
  # a comment with { braces }
  source = "git::https://github.com/hashicorp/terraform-aws-consul.git//modules/x?ref=v0.11.0"
}
'''
        deps = names(check.parse_terraform(text))
        self.assertEqual(deps[("terraform", "hashicorp/aws")], ["~> 5.0"])
        self.assertEqual(deps[("terraform", "bpg/proxmox")], ["0.66.1"])
        self.assertEqual(deps[("terraform", "terraform-aws-modules/vpc/aws")], ["5.8.1"])
        self.assertEqual(deps[("terraform", "github.com/hashicorp/terraform-aws-consul")], ["v0.11.0"])
        self.assertNotIn(("terraform", "./modules/x"), deps)

    def test_terraform_lock(self):
        text = '''
provider "registry.terraform.io/hashicorp/aws" {
  version     = "5.80.0"
  constraints = "~> 5.0"
  hashes = [
    "h1:abc=",
  ]
}
'''
        deps = names(check.parse_terraform_lock(text))
        self.assertEqual(deps[("terraform", "registry.terraform.io/hashicorp/aws")], ["5.80.0"])

    def test_terraform_lock_indented_brace_hides_no_provider(self):
        text = (
            'provider "registry.terraform.io/integrations/github" {\n  version = "6.6.0"\n  }\n\n'
            'provider "registry.terraform.io/hashicorp/aws" {\n  version = "6.80.0"\n}\n'
        )
        deps = names(check.parse_terraform_lock(text))
        self.assertEqual(deps[("terraform", "registry.terraform.io/integrations/github")], ["6.6.0"])
        self.assertEqual(deps[("terraform", "registry.terraform.io/hashicorp/aws")], ["6.80.0"])

    def test_terraform_lock_commented_versions_are_read_too(self):
        text = (
            'provider "registry.terraform.io/hashicorp/aws" {\n'
            '  # version = "5.0.0"\n  /* version = "5.0.2" */\n'
            '  version = "6.80.0" # pinned\n}\n'
        )
        deps = names(check.parse_terraform_lock(text))
        self.assertEqual(deps[("terraform", "registry.terraform.io/hashicorp/aws")], ["5.0.0", "5.0.2", "6.80.0"])

    def test_terraform_lock_commented_old_version_cannot_hide_a_new_one(self):
        old = 'provider "registry.terraform.io/hashicorp/aws" {\n  version = "6.70.0"\n}\n'
        new = 'provider "registry.terraform.io/hashicorp/aws" {\n  # version = "6.70.0"\n  version = "6.80.0"\n}\n'
        findings = check.evaluate([(".terraform.lock.hcl", old, new)], HASHICORP)
        self.assertEqual([f["after"] for f in findings], [["6.80.0"]])

    def test_terraform_lock_block_comment_markers_inside_line_comments(self):
        text = (
            '# start /*\n'
            'provider "registry.terraform.io/hashicorp/aws" {\n  version = "6.80.0"\n}\n'
            '# end */\n'
        )
        findings = check.evaluate([(".terraform.lock.hcl", "", text)], HASHICORP)
        self.assertEqual([f["after"] for f in findings], [["6.80.0"]])

    def test_terraform_lock_braces_and_comment_markers_in_strings_and_heredocs(self):
        for prefix in (
            'module "x" {\n  note = <<EOT\n{\n/*\nEOT\n}\n',
            'module "x" {\n  note = "${"{"}"\n}\n',
            'module "x" {\n  note = "${"/*"}"\n}\n',
            'provider "registry.terraform.io/integrations/github" {\n  version = "6.6.0"\n'
            '  constraints = "${true ? ">= 5.0.0" : "{"}"\n}\n',
        ):
            text = prefix + 'provider "registry.terraform.io/hashicorp/aws" {\n  version = "6.80.0"\n}\n'
            with self.subTest(prefix=prefix):
                findings = check.evaluate([(".terraform.lock.hcl", "", text)], HASHICORP)
                self.assertEqual([(f["name"], f["after"]) for f in findings],
                                 [("registry.terraform.io/hashicorp/aws", ["6.80.0"])])

    def test_terraform_lock_leading_bom(self):
        text = '\ufeffprovider "registry.terraform.io/hashicorp/aws" {\n  version = "6.80.0"\n}\n'
        deps = names(check.parse_terraform_lock(text))
        self.assertEqual(deps[("terraform", "registry.terraform.io/hashicorp/aws")], ["6.80.0"])

    def test_terraform_lock_templated_version_change_is_a_change(self):
        old = 'provider "registry.terraform.io/hashicorp/aws" {\n  version = "${"6.70.0"}"\n}\n'
        new = 'provider "registry.terraform.io/hashicorp/aws" {\n  version = "${"6.80.0"}"\n}\n'
        findings = check.evaluate([(".terraform.lock.hcl", old, new)], HASHICORP)
        self.assertEqual(len(findings), 1)
        self.assertIn("6.80.0", findings[0]["after"][0])

    def test_terraform_lock_many_blank_lines_stay_linear(self):
        import time as clock
        text = 'provider "registry.terraform.io/hashicorp/aws" {\n' + "\n" * 200000 + '  version = "6.80.0"\n}\n'
        started = clock.perf_counter()
        check.parse_terraform_lock(text)
        self.assertLess(clock.perf_counter() - started, 0.5)

    def test_terraform_lock_every_version_of_a_block_counts(self):
        text = 'provider "registry.terraform.io/hashicorp/aws" {\n  version = "5.80.0"\n  version = "6.80.0"\n}\n'
        deps = names(check.parse_terraform_lock(text))
        self.assertEqual(deps[("terraform", "registry.terraform.io/hashicorp/aws")], ["5.80.0", "6.80.0"])

    def test_terraform_lock_label_escapes_are_decoded(self):
        text = 'provider "registry.terraform.io/hashi\\u0063orp/aws" {\n  version = "6.80.0"\n}\n'
        deps = names(check.parse_terraform_lock(text))
        self.assertEqual(deps[("terraform", "registry.terraform.io/hashicorp/aws")], ["6.80.0"])
        self.assertEqual(check.denied_by("registry.terraform.io/hashicorp/aws", HASHICORP), "hashicorp/*")

    def test_terraform_lock_hidden_provider_is_a_finding(self):
        old = 'provider "registry.terraform.io/integrations/github" {\n  version = "6.6.0"\n}\n'
        new = (
            'provider "registry.terraform.io/integrations/github" {\n  version = "6.6.0"\n  }\n\n'
            'provider "registry.terraform.io/hashicorp/aws" {\n  version = "6.80.0"\n}\n'
        )
        findings = check.evaluate([(".terraform.lock.hcl", old, new)], HASHICORP)
        self.assertEqual([f["name"] for f in findings], ["registry.terraform.io/hashicorp/aws"])

    def test_dockerfile(self):
        text = """FROM --platform=$BUILDPLATFORM golang:1.24 AS build
FROM hashicorp/vault:1.18@sha256:abc AS vault
FROM build AS final
FROM scratch
FROM ${BASE}
"""
        deps = names(check.parse_dockerfile(text))
        self.assertEqual(deps[("docker", "hashicorp/vault")], ["1.18@sha256:abc"])
        self.assertEqual(deps[("docker", "golang")], ["1.24"])
        self.assertNotIn(("docker", "build"), deps)
        self.assertNotIn(("docker", "scratch"), deps)

    def test_workflow_compose_values_and_helmfile(self):
        workflow = """jobs:
  plan:
    services:
      vault:
        image: hashicorp/vault:1.15
    steps:
      - uses: actions/checkout@abc # v4
      - uses: hashicorp/setup-terraform@dfe3c3f # v4.0.1
      - uses: ./local
      - uses: docker://hashicorp/packer:1.11
"""
        deps = names(check.parse_yaml(workflow, ".github/workflows/plan.yml"))
        self.assertEqual(deps[("actions", "hashicorp/setup-terraform")], ["dfe3c3f"])
        self.assertEqual(deps[("docker", "hashicorp/vault")], ["1.15"])
        self.assertEqual(deps[("docker", "hashicorp/packer")], ["1.11"])
        self.assertNotIn(("actions", "./local"), deps)

        values = """vault:
  image:
    repository: hashicorp/vault
    tag: "1.17.6"
    pullPolicy: IfNotPresent
"""
        self.assertEqual(names(check.parse_yaml(values, "values.yaml"))[("docker", "hashicorp/vault")], ["1.17.6"])

        helmfile = """releases:
  - name: consul
    chart: hashicorp/consul
    version: 1.6.1
"""
        self.assertEqual(names(check.parse_yaml(helmfile, "helmfile.yaml"))[("helm", "hashicorp/consul")], ["1.6.1"])

    def test_image_keys_with_a_suffix(self):
        # Charts name images under keys like the Consul chart's global.imageK8S and
        # global.imageConsulDataplane, or imageName: each is an image reference too.
        values = """global:
  image: hashicorp/consul:1.20.0
  imageK8S: hashicorp/consul-k8s-control-plane:1.6.1
  imageConsulDataplane: "hashicorp/consul-dataplane:1.6.1"
  imagePullPolicy: IfNotPresent
  imagePullSecrets:
    - name: registry
server:
  imageName: docker.io/hashicorp/vault:1.18
  image_tag: "1.18"
"""
        deps = names(check.parse_yaml(values, "values.yaml"))
        self.assertEqual(deps[("docker", "hashicorp/consul")], ["1.20.0"])
        self.assertEqual(deps[("docker", "hashicorp/consul-k8s-control-plane")], ["1.6.1"])
        self.assertEqual(deps[("docker", "hashicorp/consul-dataplane")], ["1.6.1"])
        self.assertEqual(deps[("docker", "docker.io/hashicorp/vault")], ["1.18"])
        self.assertNotIn(("docker", "IfNotPresent"), deps)
        self.assertNotIn(("docker", "1.18"), deps)

    def test_uses_outside_workflows_is_not_an_action(self):
        deps = names(check.parse_yaml("x:\n  uses: hashicorp/a@v1\n", "values.yaml"))
        self.assertNotIn(("actions", "hashicorp/a"), deps)

    def test_npm_files(self):
        package = '{"dependencies": {"@hashicorp/ui": "^1.0.0"}, "devDependencies": {"jest": "29"}}'
        self.assertEqual(names(check.parse_package_json(package))[("npm", "@hashicorp/ui")], ["^1.0.0"])
        lock = '{"packages": {"": {}, "node_modules/@hashicorp/ui": {"version": "1.0.3"}}}'
        self.assertEqual(names(check.parse_package_lock(lock))[("npm", "@hashicorp/ui")], ["1.0.3"])
        yarn = '"@hashicorp/ui@^1.0.0", "@hashicorp/ui@^1.0.1":\n  version "1.0.3"\n'
        self.assertEqual(names(check.parse_yarn_lock(yarn))[("npm", "@hashicorp/ui")], ["1.0.3"])
        pnpm = "lockfileVersion: '9.0'\n\npackages:\n\n  '@hashicorp/ui@1.0.3':\n    resolution: {}\n"
        self.assertEqual(names(check.parse_pnpm_lock(pnpm))[("npm", "@hashicorp/ui")], ["1.0.3"])

    def test_npm_aliases_match_the_installed_package(self):
        # An alias installs another package: match on the package, not the local name.
        package = '{"dependencies": {"ui": "npm:@hashicorp/ui@^1.0.0"}}'
        self.assertEqual(names(check.parse_package_json(package))[("npm", "@hashicorp/ui")], ["^1.0.0"])
        upper = '{"dependencies": {"ui": "NPM:@hashicorp/ui@^2.0.0"}}'
        self.assertEqual(names(check.parse_package_json(upper))[("npm", "@hashicorp/ui")], ["^2.0.0"])
        # Moving a denied package to an alias, or back, at the same range changes nothing.
        plain = '{"dependencies": {"@hashicorp/ui": "^1.0.0"}}'
        denied = check.parse_denylist("@hashicorp/*")
        self.assertEqual(check.evaluate([("package.json", plain, package)], denied), [])
        self.assertEqual(check.evaluate([("package.json", package, plain)], denied), [])
        lock = '{"packages": {"": {}, "node_modules/ui": {"name": "@hashicorp/ui", "version": "1.0.3"}}}'
        self.assertEqual(names(check.parse_package_lock(lock))[("npm", "@hashicorp/ui")], ["1.0.3"])
        yarn = '"ui@npm:@hashicorp/ui@^1.0.0":\n  version "1.0.3"\n'
        self.assertEqual(names(check.parse_yarn_lock(yarn))[("npm", "@hashicorp/ui")], ["1.0.3"])
        before = '{"packages": {"node_modules/ui": {"name": "@hashicorp/ui", "version": "1.0.3"}}}'
        after = before.replace("1.0.3", "1.0.4")
        findings = check.evaluate([("package-lock.json", before, after)], check.parse_denylist("@hashicorp/*"))
        self.assertEqual([f["name"] for f in findings], ["@hashicorp/ui"])

    def test_requirements_keep_the_url_fragment_of_a_direct_reference(self):
        # pip strips a comment only at the line start or after whitespace (its COMMENT_RE),
        # so `#subdirectory=` is part of the URL.
        before = "hvac @ git+https://x/hvac.git@v2#subdirectory=hvac-2.3  # pinned\n"
        after = before.replace("hvac-2.3", "hvac-2.4")
        self.assertEqual(names(check.parse_requirements(before))[("python", "hvac")],
                         ["git+https://x/hvac.git@v2#subdirectory=hvac-2.3"])
        self.assertEqual(len(check.evaluate([("requirements.txt", before, after)], check.parse_denylist("hvac"))), 1)

    def test_npm_aliases_in_legacy_locks_and_uppercase_yarn_keys(self):
        denied = check.parse_denylist("lodash")
        v1 = '{"lockfileVersion": 1, "dependencies": {"local": {"version": "npm:lodash@4.17.20"}}}'
        self.assertEqual(names(check.parse_package_lock(v1))[("npm", "lodash")], ["4.17.20"])
        self.assertEqual(len(check.evaluate([("package-lock.json", v1, v1.replace("4.17.20", "4.17.21"))], denied)), 1)
        yarn = '"local@NPM:lodash@^4.17.0":\n  version "4.17.20"\n'
        self.assertEqual(names(check.parse_yarn_lock(yarn))[("npm", "lodash")], ["4.17.20"])
        # An alias with no range installs `*`, as npm-package-arg defaults it.
        bare = names(check.parse_package_json('{"dependencies": {"local": "npm:lodash"}}'))
        self.assertEqual(bare[("npm", "lodash")], ["*"])

    def test_requirements_long_whitespace_is_linear(self):
        import time
        start = time.monotonic()
        check.parse_requirements("hvac==1" + " " * 40000 + "\n")
        self.assertLess(time.monotonic() - start, 0.5)

    def test_yaml_long_whitespace_is_linear(self):
        import time
        start = time.monotonic()
        check.parse_yaml("image: x" + " " * 40000 + "\n", "values.yaml")
        self.assertLess(time.monotonic() - start, 0.5)

    def test_requirements_strip_every_continuation_backslash(self):
        # pip strips all backslashes around a continued line, as join_lines does.
        deps = names(check.parse_requirements("\\\\\nrequests==2.32.4\n"))
        self.assertEqual(deps[("python", "requests")], ["==2.32.4"])

    def test_requirements(self):
        deps = names(check.parse_requirements("hvac==2.3.0  # vault client\n-r other.txt\nrequests\n"))
        self.assertEqual(deps[("python", "hvac")], ["==2.3.0"])
        self.assertEqual(deps[("python", "requests")], [""])

    def test_requirements_whole_specifier_and_direct_reference(self):
        # Every clause counts, in any order, and a direct reference's URL is its version.
        deps = names(check.parse_requirements(
            "hvac>=2.0, <3.0\nconsul @ git+https://github.com/hashicorp/consul-py@v1.2 ; python_version>'3.8'\n"))
        self.assertEqual(deps[("python", "hvac")], ["<3.0,>=2.0"])
        self.assertEqual(deps[("python", "consul")], ["git+https://github.com/hashicorp/consul-py@v1.2"])
        widened = names(check.parse_requirements("hvac<4.0,>=2.0\n"))
        self.assertNotEqual(widened[("python", "hvac")], deps[("python", "hvac")])
        same = names(check.parse_requirements("hvac >=2.0,<3.0\n"))
        self.assertEqual(same[("python", "hvac")], deps[("python", "hvac")])

    def test_requirements_ignore_hashes_continuations_and_parentheses(self):
        # Hash pinning, a continuation and parentheses change no version.
        plain = names(check.parse_requirements("hvac==2.3.0\n"))[("python", "hvac")]
        for text in ("hvac==2.3.0 \\\n    --hash=sha256:abc \\\n    --hash=sha256:def\n",
                     "hvac==2.3.0 --hash=sha256:abc\n",
                     "hvac (==2.3.0)\n"):
            with self.subTest(text=text):
                self.assertEqual(names(check.parse_requirements(text))[("python", "hvac")], plain)
        self.assertEqual(names(check.parse_requirements("hvac (>=2.0, <3.0)\n"))[("python", "hvac")],
                         names(check.parse_requirements("hvac (<3.0,>=2.0)\n"))[("python", "hvac")])
        direct = names(check.parse_requirements("consul @ git+https://x/consul-py@v1.2 --hash=sha256:abc \\\n"))
        self.assertEqual(direct[("python", "consul")], ["git+https://x/consul-py@v1.2"])

    def test_parser_selection(self):
        self.assertIsNotNone(check.parser_for("svc/go.mod"))
        self.assertIsNotNone(check.parser_for("infra/main.tf"))
        self.assertIsNotNone(check.parser_for("Dockerfile.dev"))
        for name in ("build/Dockerfile-arm64", "Dockerfile_dev", "Containerfile.dev", "app.dockerfile"):
            with self.subTest(name=name):
                self.assertIs(check.parser_for(name), check.parse_dockerfile)
        self.assertIsNot(check.parser_for("Dockerfile.dockerignore"), check.parse_dockerfile)
        self.assertIsNot(check.parser_for("dockerfile-lint.yml"), check.parse_dockerfile)
        self.assertIsNotNone(check.parser_for("charts/x/values.yaml"))
        self.assertIsNone(check.parser_for("README.md"))
        self.assertIsNone(check.parser_for("main.go"))

    def test_unparsable_file_is_skipped(self):
        self.assertEqual(check.parse("package.json", "{not json"), {})


class EvaluateTest(unittest.TestCase):
    TF_OLD = 'terraform {\n  required_providers {\n    aws = { source = "hashicorp/aws", version = "~> 5.0" }\n  }\n}\n'
    TF_NEW = TF_OLD.replace("~> 5.0", "~> 6.0")

    def test_existing_pin_left_alone(self):
        # A change elsewhere in the file keeps the frozen version: not a finding.
        head = self.TF_OLD + 'resource "x" "y" {}\n'
        self.assertEqual(check.evaluate([("main.tf", self.TF_OLD, head)], HASHICORP), [])

    def test_requirement_change_on_a_continuation_line_is_denied(self):
        # pip joins a line ending in `\` with the next, so a clause there is part of the version.
        patterns = check.parse_denylist("hvac,requests")
        for before, after in (("hvac>=2.0,\\\n    <3.0\n", "hvac>=2.0\n"),
                              ("requests==2\\\n.32.3\n", "requests==2\\\n.32.4\n"),
                              ("hvac>=2.0,\\\n    <3.0\n", "hvac>=2.0,\\\n    <3.0,!=2.5\n")):
            with self.subTest(before=before, after=after):
                self.assertEqual(len(check.evaluate([("requirements.txt", before, after)], patterns)), 1)
        same = ("hvac==2.3.0\n", "hvac==2.3.0 \\\n    --hash=sha256:abc\n")
        self.assertEqual(check.evaluate([("requirements.txt",) + same], patterns), [])

    def test_version_bump_is_denied(self):
        findings = check.evaluate([("main.tf", self.TF_OLD, self.TF_NEW)], HASHICORP)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["name"], "hashicorp/aws")
        self.assertEqual(findings[0]["before"], ["~> 5.0"])
        self.assertEqual(findings[0]["after"], ["~> 6.0"])

    def test_new_dependency_is_denied(self):
        findings = check.evaluate([("go.mod", None, "require github.com/hashicorp/vault/api v1.16.0\n")], HASHICORP)
        self.assertEqual([f["name"] for f in findings], ["github.com/hashicorp/vault/api"])
        self.assertEqual(findings[0]["before"], [])

    def test_renamed_file_base_is_read_under_its_previous_name(self):
        text = "jobs:\n  a:\n    steps:\n      - uses: hashicorp/setup-terraform@v3\n"
        moved = [(".github/workflows/x.yml", text, text, "docs/example.yml")]
        findings = check.evaluate(moved, HASHICORP)
        self.assertEqual([f["name"] for f in findings], ["hashicorp/setup-terraform"])
        self.assertEqual(findings[0]["before"], [])
        # A rename between two names the same parser reads keeps its baseline.
        same = [(".github/workflows/x.yml", text, text, ".github/workflows/old.yml")]
        self.assertEqual(check.evaluate(same, HASHICORP), [])

    def test_collect_changes_pairs_a_rename_with_its_previous_name(self):
        class FakeGitHub:
            def content(self, path, ref):
                return f"{ref}:{path}"
        files = [{"filename": "go.mod", "status": "renamed", "previous_filename": "docs/go.mod.txt"}]
        changes = check.collect_changes(FakeGitHub(), files, "b", "h")
        self.assertEqual(changes, [("go.mod", "b:docs/go.mod.txt", "h:go.mod", "docs/go.mod.txt")])

    def test_main_runs_end_to_end_on_a_rename(self):
        from unittest import mock
        text = "jobs:\n  a:\n    steps:\n      - uses: hashicorp/setup-terraform@v3\n"

        class FakeGitHub:
            def __init__(self, *args):
                pass

            def pull(self, number):
                return {"base": {"sha": "b"}, "head": {"sha": "h"}, "changed_files": 1}

            def files(self, number, declared):
                return [{"filename": ".github/workflows/x.yml", "status": "renamed",
                         "previous_filename": "docs/example.yml"}]

            def merge_base(self, base_sha, head_sha):
                return base_sha

            def content(self, path, ref):
                return text

        env = {"GH_TOKEN": "t", "REPO": "o/r", "PR_NUMBER": "1", "DENYLIST": "hashicorp/*"}
        with mock.patch.object(check, "GitHub", FakeGitHub), mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(check.main(), 1)

    def test_removal_is_allowed(self):
        self.assertEqual(check.evaluate([("main.tf", self.TF_OLD, None)], HASHICORP), [])

    def test_other_packages_pass(self):
        old = "require github.com/stretchr/testify v1.9.0\n"
        new = "require github.com/stretchr/testify v1.10.0\n"
        self.assertEqual(check.evaluate([("go.mod", old, new)], HASHICORP), [])

    def test_lock_bump_is_denied(self):
        old = 'provider "registry.terraform.io/hashicorp/aws" {\n  version = "5.80.0"\n}\n'
        new = old.replace("5.80.0", "5.81.0")
        findings = check.evaluate([(".terraform.lock.hcl", old, new)], HASHICORP)
        self.assertEqual(findings[0]["after"], ["5.81.0"])

    def test_render(self):
        findings = check.evaluate([("main.tf", self.TF_OLD, self.TF_NEW)], HASHICORP)
        md = check.render(findings)
        self.assertIn("| `hashicorp/aws` (terraform) | `main.tf` | `~> 5.0` | `~> 6.0` | `hashicorp/*` |", md)
        self.assertIn("DEPENDENCY_DENYLIST", md)
        self.assertNotIn("DRY RUN", md)
        self.assertIn("DRY RUN", check.render(findings, dry_run=True))
        self.assertEqual(check.render([]), "")

    def test_pipe_in_name_does_not_break_the_table(self):
        md = check.render([{"file": "f", "ecosystem": "npm", "name": "a|b", "pattern": "a*",
                            "before": [], "after": ["1"]}])
        self.assertIn("`a\\|b`", md)


if __name__ == "__main__":
    unittest.main(verbosity=1)
