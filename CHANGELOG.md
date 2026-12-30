# Shared-workflows-public Changelog

## [1.42.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.42.0)

✨ Features:
- `dependabot-card-sweep.yml` now accepts a `push` on the default branch (any other ref or event still ends with a notice), and `quiet_minutes` now accepts `0` (it was 1 to 1440; the default stays 20). `self-dependabot-card.yml` passes `quiet_minutes: 0` on a push, so the run of a merge can end the card instead of leaving it open until the next merge or Monday. (#155, @bedatty)

🔄 Behavior changes:
- The Dependabot card sweep no longer runs every hour. It now runs on every push to `main` and on Mondays at 14:07 UTC, so retries, the watchdog, a second batch and the end of a card nobody owns wait for the next run. The first push run after this release fails once, before any GitHub or Slack call, because the composite at `@v1` still refuses `0` until `v1` is moved. No action is needed, and the next run is normal. (#155, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.41.2...v1.42.0)

---

## [1.41.2](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.41.2)

🧰 Maintenance:
- Updated dependencies, including `securego/gosec` from `2.30.0` to `2.31.0`, `actions/create-github-app-token` and `crazy-max/ghaction-import-gpg` in the release group, the `github/codeql-action` `upload-sarif`, `init`, `autobuild` and `analyze` actions in the github-security group, and `Homebrew/actions/setup-homebrew` from `f119db709c0cd61731df77f0dd22c87511ee9b6a` to `8cb84bb24421587dec8b6428eaff69339e71b29c`. (#151, #142, #121, #152, @dependabot)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.41.1...v1.41.2)

---

## [1.41.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.41.1)

🔄 Behavior changes:
- The Dependabot card sweep in `self-dependabot-card.yml` now runs automatically every hour at minute 7 instead of only on manual runs, and scheduled runs post for real using the defaults (72 hours of closed pull requests, the channel of `HOB_BOT_DEPENDABOT_CARD_CHANNEL`), while manual runs remain dry runs by default. To stop it, run `gh workflow disable self-dependabot-card.yml`; the schedule ignores `only_prs` and `channel`, so disable the workflow during test runs. (#153, @bedatty)

🧰 Maintenance:
- Updated the docs that said the sweep had no schedule, tightened the end-to-end test for `only_prs` and clarified a docstring, with no change to the sweep's behavior. (#153, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.41.0...v1.41.1)

---

## [1.41.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.41.0)

✨ Features:
- `dependabot-card-sweep.yml` and `dependabot-repo-card` now take an optional `only_prs` (`only-prs`) input for test runs, so only the listed Dependabot pull requests can open or join a card in that run. Leaving it empty keeps the current behaviour. (#150, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.40.0...v1.41.0)

---

## [1.40.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.40.0)

✨ Features:
- The `alert` input of `dependabot-card-sweep.yml` and `dependabot-repo-card` now also accepts a user group's `@handle` (for example `@devops`), in addition to the group id, which keeps working unchanged. To use a handle, give the bot the `usergroups:read` scope. (#149, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.39.1...v1.40.0)

---

## [1.39.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.39.0)

✨ Features:
- Added the reusable workflow `dependabot-card-sweep.yml`, which posts one Slack card per repository for its Dependabot pull requests. It sweeps from the default branch with an Actions secret, so no Dependabot copy of `HOB_BOT_SLACK_TOKEN` is needed. `dependabot-card.yml` and the `dependabot-card` routine of `routine.yml` are now deprecated but keep working as before. (#147, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.38.0...v1.39.0)

---

## [1.38.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.38.0)

✨ Features:
- Added a new composite, `src/notify/dependabot-repo-card`, that runs a repository-wide Dependabot card sweep. No workflow calls it yet, so nothing changes until you call it yourself. (#145, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.37.0...v1.38.0)

---

## [1.37.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.37.0)

✨ Features:
- The `gitops-chart-update` workflow accepts an optional `registry-token` input for the `ghcr.io` login. If you leave it unset, the login keeps using `gitops-token` as before. (#146, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.36.10...v1.37.0)

---

## [1.36.10](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.36.10)

🧰 Maintenance:
- Tightened the repository's own pull request validation CI so its secrets are no longer available to Dependabot runs, with no changes to any reusable workflow or composite. (#144, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.36.9...v1.36.10)

---

## [1.36.9](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.36.9)

🧰 Maintenance:
- The repository's own CI no longer passes a secret to `pull_request` runs of its self-routine check, and callers of `routine.yml` and `dependabot-card.yml` are not affected. (#143, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.36.8...v1.36.9)

---

## [1.36.8](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.36.8)

🛠️ Fixes:
- The `helm-update-chart`, `version-propagation` and `helm-image-refs` workflows no longer start the `mikefarah/yq` container. They use the runner's yq, as they already did. (#141, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.36.7...v1.36.8)

---

## [1.36.7](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.36.7)

⚠️ Breaking changes / action required:
- Signing jobs now use the `RELEASE_RUNNERS` chain and no longer read `GENERAL_RUNNERS`, `PUBLISH_RUNNERS` or `PUBLIC_RUNNERS`, which keeps signing keys off Blacksmith runners. If you customized those variables for signing, move that setting to `RELEASE_RUNNERS` and keep it defined and visible to every caller. If you enable `runner_labels_check`, also switch your own signing jobs to the release chain. Workflow inputs, outputs and secret names are unchanged. (#138, @fredcamaral)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.36.6...v1.36.7)

---

## [1.36.6](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.36.6)

⚠️ Breaking changes / action required:
- The `src/lint/runner-labels` check no longer exempts self-hosted labels, so a caller with a literal `eveo-*` value in `runs-on` now fails the check. Replace the literal label with the job variable. (#137, @fredcamaral)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.36.5...v1.36.6)

---

## [1.36.4](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.36.4)

🛠️ Fixes:
- The schema summary in Helm upgrade guides no longer prints a false "no longer restricts", "now accepts keys" or "now accepts: X" line for root key rules, conditional key limits or combined `propertyNames` rules. It now prints a neutral line that points you to the raw diff. (#134, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.36.3...v1.36.4)

---

## [1.36.3](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.36.3)

🛠️ Fixes:
- Upgrade guides generated by `helm-upgrade-doc` now report changes to a chart's `values.schema.json`, including keys that are newly accepted, removed, required or rejected. When the generated guide leaves such keys out, a dedicated section is added. The guide no longer says nothing changed when the schema did, and a warning flags any such wording that remains. (#132, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.36.2...v1.36.3)

---

## [1.36.2](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.36.2)

🧰 Maintenance:
- Updated the `helm/kind-action` dependency from `1.12.0` to `1.15.2`. (#93, @dependabot)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.36.1...v1.36.2)

---

## [1.36.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.36.1)

🛠️ Fixes:
- When several components of a chart share a new env var, the components that have no ConfigMap of their own are now always listed under "Env Vars Not Wired". Before, some of them were dropped depending on the order of the payload. (#130, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.36.0...v1.36.1)

---

## [1.36.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.36.0)

✨ Features:
- The `helm-update-chart` workflow now wires new env vars into charts that keep a marked ConfigMap at `templates/configmap.yaml`, including hyphenated values keys. Charts whose root ConfigMap passes `<key>.configmap` through a range, and directory-layout charts that already have a `values.schema.json`, also get the key added to that schema's allowlist. (#129, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.35.1...v1.36.0)

---

## [1.35.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.35.1)

🛠️ Fixes:
- When a newer chart update pull request supersedes an older one, the older one is no longer closed if it is a `feat(` change or has extra commits. It stays open with a comment, and the new pull request carries an Attention note so it is reviewed instead of auto-merged. (#128, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.35.0...v1.35.1)

---

## [1.35.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.35.0)

✨ Features:
- New optional `dependabot-card` routine in `routine.yml`, off by default. It runs only when named, and only on a manual run or for pull requests opened by `dependabot[bot]`. `dependabot-card.yml` can still be called directly, and callers that do not name the routine see no change. (#127, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.34.1...v1.35.0)

---

## [1.34.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.34.0)

✨ Features:
- A new reusable workflow `dependabot-card.yml` and a `kind: dependabot-pr` option on the `slack-issue-card` composite open a Severino card in Slack and tag a triage agent for each Dependabot pull request. To use it, `HOB_BOT_SLACK_TOKEN` must also exist as a Dependabot secret; existing callers are unaffected. (#124, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.33.2...v1.34.0)

---

## [1.33.2](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.33.2)

⚠️ Breaking changes / action required:
- Callers of `chart-bump-merge.yml` must grant `actions: read` and `statuses: read` in both the merge and the sweep jobs before this reaches `tier-1`, because GitHub checks every job of a called workflow, skipped ones included, against the caller's grant, and a caller without it fails to start. Once the grant is in place, chart bumps in private and internal repositories merge on their own. (#120, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.33.1...v1.33.2)

---

## [1.33.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.33.1)

🛠️ Fixes:
- The dependency denylist check now reads every provider block in a `.terraform.lock.hcl`, including a block that follows one closed by an indented brace, and ignores commented-out versions. (#119, @bedatty)

🧰 Maintenance:
- Docs: `docs/helm-chart-standard.md` has a new Unit Tests section, which recommends that chart unit tests set the image version they expect inside the test instead of reading it from values the chart bump bot rewrites on each release. (#118, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.33.0...v1.33.1)

---

## [1.33.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.33.0)

🔄 Behavior changes:
- Pull requests targeting `maintenance/*` no longer fail on filesystem and image vulnerabilities or unmet health policies. These findings are now reported without blocking the merge, for every caller, including callers of `go-pr-validation.yml`. Secrets, scan errors, CodeQL, pre-release pins and TTL still block, and direct callers of `pr-security-scan.yml` can restore the old behavior with `advisory_branch_patterns: ''`. (#117, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.32.2...v1.33.0)

---

## [1.32.2](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.32.2)

🛠️ Fixes:
- The ignore-file expiry (TTL) check in `pr-security-scan` now treats an entry with a timestamp expiry as expired only once that exact moment has passed, matching how Trivy compares it. Previously such an entry was treated as expired for the whole day. (#116, @bedatty)

🧰 Maintenance:
- No dependency, CI, build, test or docs changes in this release.

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.32.1...v1.32.2)

---

## [1.32.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.32.1)

🛠️ Fixes:
- The dependency denylist now checks a file renamed into a manifest path against an empty baseline instead of its own old content. (#115, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.32.0...v1.32.1)

---

## [1.32.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.32.0)

✨ Features:
- `pr-security-scan` now reports expired `.trivyignore` entries on every pull request. To block merges on entries that have been expired longer than `TRIVYIGNORE_TTL_GRACE_DAYS` (default 30 days), set the `TRIVYIGNORE_TTL_ENFORCE` Actions variable to `true`. (#114, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.31.2...v1.32.0)

---

## [1.31.2](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.31.2)

🛠️ Fixes:
- `helm-update-chart.yml` no longer lowers a component version or `appVersion`. When the requested version is a lower semver than the image tag already in `values.yaml`, that component is left unchanged and the run logs a warning instead of failing. The PR body lists each skipped downgrade under "⚠️ Downgrade Requested but Not Applied" so a reviewer can apply an intended downgrade by hand. If every component would go down, no PR is opened. (#113, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.31.1...v1.31.2)

---

## [1.31.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.31.0)

✨ Features:
- PR Validation now blocks a pull request that adds a package listed in the `DEPENDENCY_DENYLIST` organization variable, or changes its version. If the variable is empty, nothing changes. (#110, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.30.1...v1.31.0)

---

## [1.30.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.30.1)

🛠️ Fixes:
- `severino-ticket-delete` now also finds a ticket whose link Slack stored with a label (`<url|label>`), just as it does for a ticket a person posted. (#109, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.30.0...v1.30.1)

---

## [1.30.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.30.0)

✨ Features:
- A new reusable workflow and composite, `severino-ticket-delete`, removes a pull request's Severino review card when the pull request is closed without a merge. Hob-bot posts `@Severino delete` in the ticket thread, and it only applies to pull requests that have a Severino review ticket. (#108, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.29.0...v1.30.0)

---

## [1.29.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.29.0)

✨ Features:
- `helm-update-chart` accepts two new optional inputs, `ticket_classification` and `ticket_agent`, which set the label reply and the agent tag on the Severino review ticket. Both default to empty, so existing callers need no changes. (#107, @bedatty)

🔄 Behavior changes:
- `helm-update-chart` now sends the Severino review ticket through `severino-ticket`. It no longer posts a Severino mention for a mainline PR, whatever its `base_branch`, even when it receives a bot mention. (#107, @bedatty)
- A maintenance-line PR handled by `helm-update-chart` now also gets the `needs-human-review` and `severino-ticket-sent` labels. Maintenance lines are still not auto-merged. (#107, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.28.1...v1.29.0)

---

## [1.28.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.28.1)

🛠️ Fixes:
- In `severino-ticket`, the label reply and the agent tag now work when `slack-channel` is set to a `#name`. (#106, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.28.0...v1.28.1)

---

## [1.28.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.28.0)

🔄 Behavior changes:
- `slack-notify` now posts Slack notifications straight to the webhook instead of pulling a third-party container image. The message is the same and callers do not need to change anything. (#105, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.27.0...v1.28.0)

---

## [1.27.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.27.0)

✨ Features:
- Callers whose run waits on an approval after the release can set `announcement_awaiting_approval: true` to add an "Approve action" button to the Slack release announcement. (#104, @bedatty)

🔄 Behavior changes:
- The Slack release announcement now has a "New Release Published" title with its fields below it, and it no longer repeats the repository when it names the product. (#104, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.26.0...v1.27.0)

---

## [1.26.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.26.0)

✨ Features:
- The `severino-ticket` composite action can now follow up on the ticket it sends, using the new opt-in inputs `classification` and `agent` (a Slack user id). It waits up to `wait-seconds` for the card to be confirmed and returns its key in the new `card-key` output. It then applies the requested label and tags the review agent last. (#101, @bedatty)
- `chart-bump-automerge.yml` and `chart-bump-merge.yml` pass the new options through as `ticket_classification` and `ticket_agent`, both empty by default, so nothing changes until a caller sets them. A refused post, an unreadable thread, a refusal or a timeout during the follow-up is logged as a warning with the thread ts and does not fail the step. (#101, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.25.0...v1.26.0)

---

## [1.25.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.25.0)

🔄 Behavior changes:
- The Slack release announcement now uses the run summary layout. It shows the tag type, previous tag and tag commit, with buttons to the release, the run and the compare view. No caller change is needed. (#103, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.24.0...v1.25.0)

---

## [1.24.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.24.0)

✨ Features:
- `chart-bump-classify`, used by `chart-bump-automerge.yml` and `chart-bump-merge.yml`, now treats a chart moving from `X.Y.Z-beta.N` or `X.Y.Z-rc.N` to a plain stable `X.Y.Z` as a routine bump, as long as it stays on the same major and is not lower. Stable to beta/rc, pre-release to pre-release, other pre-release kinds, downgrades and major bumps still wait for a human, and every other rule is unchanged. (#102, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.23.8...v1.24.0)

---

## [1.23.8](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.23.8)

🛠️ Fixes:
- A numeric template default on a password key, such as `| default "123456"`, is now flagged as a credential by `template-default-secret` and `secret-in-configmap`. Charts that use such defaults may now report findings they did not before. (#100, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.23.7...v1.23.8)

---

## [1.23.7](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.23.7)

🛠️ Fixes:
- `dual-secret-infra-password` now accepts a `required` infra password that is gated on the external or disabled path, as the standard prescribes. (#99, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.23.6...v1.23.7)

---

## [1.23.6](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.23.6)

🛠️ Fixes:
- The render gate now also reports an Ingress that reaches the health port through `spec.defaultBackend`, or through a Service port that is the health port. (#96, @bedatty)
- `secret-in-configmap` now flags a credential-shaped ConfigMap key whose template default is empty. If a flagged key is not a credential, add a `configmap_key_waivers` entry for it. (#98, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.23.5...v1.23.6)

---

## [1.23.5](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.23.5)

⚠️ Breaking changes / action required:
- The render gate now fails a chart whose rendered output contains a document that `yaml.v3` cannot decode, such as one with a duplicated mapping key, instead of skipping that document in every assertion. If a chart that passed before now fails, fix the offending manifest so it decodes cleanly. (#95, @bedatty)

🛠️ Fixes:
- `secret-in-configmap` no longer reports the keys of a Secret that shares a template file with a ConfigMap. It now judges only the ConfigMap documents. (#97, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.23.4...v1.23.5)

---

## [1.23.4](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.23.4)

⚠️ Breaking changes / action required:
- Direct callers of `slack-issue-card` should switch to passing the issue as `issue-file`. The `issue-title`, `issue-url`, `issue-author` and `issue-body` inputs still work but are deprecated. (#94, @bedatty)

🔒 Security:
- The issue-card routine no longer writes the issue author's login or the issue body into the Actions log. (#94, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.23.3...v1.23.4)

---

## [1.23.3](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.23.3)

🧰 Maintenance:
- Updated dependencies: `actions/create-github-app-token` from `3.3.0` to `3.4.0` and `actions/setup-node` from `7.1.0` to `7.2.0`. (#91, @dependabot; #90, @dependabot)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.23.2...v1.23.3)

---

## [1.23.2](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.23.2)

🛠️ Fixes:
- `gitops-chart-update` no longer fails a release when an Argo CD app briefly reads `Degraded` during a rollout, because the health wait is now retried. (#88, @juvenal-lerian)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.23.1...v1.23.2)

---

## [1.23.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.23.1)

🛠️ Fixes:
- The Slack issue card now reads the form's own Priority and Classification, even when the issue body contains pasted code blocks. (#87, @juvenal-lerian)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.23.0...v1.23.1)

---

## [1.23.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.23.0)

✨ Features:
- New opt-in routine `issue-card` in `routine.yml` posts an issue to Slack so Severino opens a task card from the issue form's Priority and Classification. It only acts on issues opened by organization members, owners or repository collaborators; bots and any other author are skipped with a notice. (#85, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.22.0...v1.23.0)

---

## [1.22.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.22.0)

✨ Features:
- A dry run of `helm-chart-release.yml` started from a dispatch can now take an optional `charts` list, so you can choose which charts the dry run covers. (#84, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.21.0...v1.22.0)

---

## [1.21.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.21.0)

✨ Features:
- New reusable workflow `helm-chart-release.yml` is available for chart repositories, with a caller example for each repo described in `docs/helm-chart-release.md`. (#83, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.20.1...v1.21.0)

---

## [1.20.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.20.1)

🛠️ Fixes:
- When a readiness timeout happens in deep mode of the Helm install test, the pod diagnosis (describe and logs) is now printed right away in its own log group, instead of only at the end of the run. Previously the end-of-run output showed the pods from the last leg rather than the ones that timed out, so the cause of the first timeout was lost. (#82, @bedatty)

🧰 Maintenance:
- Documentation for the Helm install test (examples and input table) and the private-image note for the image-refs check now say that private GHCR packages must grant the repository read access through "Manage Actions access", with the job token used and no GHCR secret passed, and the install test now asserts that the diagnosis runs immediately after a timed-out install. (#82, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.20.0...v1.20.1)

---

## [1.20.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.20.0)

✨ Features:
- A new reusable workflow, `helm-install-test.yml`, installs and upgrades each changed chart in kind. It supports mode variants, an allow-failure list and per-chart CI licenses. (#81, @bedatty)
- A new reusable workflow, `helm-image-refs.yml`, fails a pull request when a chart references an image that was never published. (#80, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.19.0...v1.20.0)

---

## [1.19.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.19.0)

✨ Features:
- `helm-chart-standard.yml` now accepts `static_mode: baseline`, which gates static rules against a committed baseline so repositories with existing violations can adopt the standard. (#79, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.18.0...v1.19.0)

---

## [1.18.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.18.0)

✨ Features:
- Added a `helm-chart-standard.yml` reusable workflow and a `src/lint/helm-chart-standard` composite that validate Helm charts against the Lerian chart standard. Callers own and define their own exceptions. (#77, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.17.1...v1.18.0)

---

## [1.17.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.17.1)

🛠️ Fixes:
- `changed-paths` now lists only a pull request's own files, no longer including newer commits on the base branch. (#76, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.17.0...v1.17.1)

---

## [1.17.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.17.0)

✨ Features:
- `helm-alpha-release.yml` now works out the chart from the branch name when `chart` is empty, provided the branch follows the `<feature|fix|chore>-<chart>/<goal>` pattern. (#75, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.16.0...v1.17.0)

---

## [1.16.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.16.0)

✨ Features:
- A new composite, `src/config/changed-charts`, works out which charts a pull request changes and returns them as a JSON matrix and as a list, so you can run per-chart pull request gates. (#73, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.15.0...v1.16.0)

---

## [1.15.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.15.0)

✨ Features:
- `chart-bump-automerge` and `chart-bump-merge` can now auto-merge push-bot Helm upgrade-guide pull requests when `docs_automerge_enabled` is set. These pull requests have their own required checks and go through the same merge and ticket flow as chart bumps. (#72, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.14.0...v1.15.0)

---

## [1.14.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.14.0)

🔄 Behavior changes:
- The `chart-bump-merge` sweep now closes bot chart bumps that the base branch has already moved past, meaning every proposed version is at or below the base, instead of ticketing them. No action is needed, but obsolete bumps will no longer produce tickets. (#71, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.13.0...v1.14.0)

---

## [1.13.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.13.0)

✨ Features:
- New reusable workflows `chart-bump-automerge` and `chart-bump-merge`, with the composites `chart-bump-classify`, `chart-bump-checks` and `severino-ticket`, classify Helm chart bumps made by the push bot. Routine bumps are merged automatically once CI is green, and the rest are sent to a human through a Severino ticket. (#68, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.12.5...v1.13.0)

---

## [1.12.5](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.12.5)

🛠️ Fixes:
- The `codeql-init` and `codeql-analyze` composites now use `github/codeql-action` `v4.39.5`, the same version the workflows use. (#69, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.12.4...v1.12.5)

---

## [1.12.4](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.12.4)

🧰 Maintenance:
- Updated dependencies, including `actions/create-github-app-token` from `3.3.0` to `3.4.0` and a group of four updates to the GitHub security-related dependencies.

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.12.3...v1.12.4)

---

## [1.12.3](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.12.3)

🧰 Maintenance:
- Bumped the `actions/setup-go` dependency from `7.0.0` to `7.1.0` in the actions-core group. (#55, @dependabot)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.12.2...v1.12.3)

---

## [1.12.2](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.12.2)

✨ Features:
- Release notes longer than `release_notes_max_chars` no longer stop the release. The GitHub Release body is cut to the limit and ends with a link to the full list of changes. Set `truncate_oversized_release_notes: false` to keep the previous behavior of failing. (#66, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.12.1...v1.12.2)

---

## [1.12.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.12.1)

🛠️ Fixes:
- The release-notes size guard no longer crashes with "Argument list too long" when release notes exceed 128 KiB; it now reports the oversize error it was meant to. (#65, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.12.0...v1.12.1)

---

## [1.12.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.12.0)

✨ Features:
- `pr-validation` now warns, without blocking, when a `feat` or `fix` pull request omits the `## Release note` section or leaves it empty, if the repository's PR template asks for that section. Repositories whose template has no such section see no change. (#64, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.11.0...v1.12.0)

---

## [1.11.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.11.0)

✨ Features:
- Added a composite in `pr-validation` that checks a pull request's release note section. No workflow calls it yet, so existing runs are unaffected. (#63, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.10.1...v1.11.0)

---

## [1.10.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.10.1)

🛠️ Fixes:
- Release notes no longer open with an extra line naming the repository and version above the first section, as the notes for `v1.10.0` did. Any text above the first section header is now removed from notes built from pull requests, and notes built only from commit subjects are unchanged. (#62, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.10.0...v1.10.1)

---

## [1.10.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.10.0)

Release notes for shared-workflows-public `v1.10.0`

✨ Features:
- The changelog generator is now called `release-notes`, because it takes its model from the `CHANGELOG_MODEL` variable and defaults to `anthropic/claude-sonnet-5.5`, not OpenAI. There is a new `release-notes.yml` workflow that takes a `model` input and a `src/changelog/release-notes` composite action that takes a `model` input. `release.yml` also gains a `changelog_model` input. The model is chosen in this order: `changelog_model`, then `openai_model`, then `vars.CHANGELOG_MODEL`, then `anthropic/claude-sonnet-5.5`. (#61, @bedatty)

🔄 Behavior changes:
- `gptchangelog.yml`, the `src/changelog/gptchangelog` action and the `openai_model` input of `release.yml` are deprecated but still work with all their previous inputs and outputs. The workflow maps `openai_model` to `model`, and the action forwards to `src/changelog/release-notes@v1` and prints a deprecation notice. Move to `release-notes.yml`, `src/changelog/release-notes` and `changelog_model` when convenient, following the migration section in `docs/release-notes.md`. The new `release-notes.yml` no longer has the `runner_type`, `shared_paths` and `path_level` inputs, which already had no effect. (#61, @bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.9.0...v1.10.0)

---

## [1.9.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.9.0)

✨ Features:
- The `gptchangelog` release-notes generator now reads the pull requests in a release's range instead of only commit subjects, so the notes describe what each change does for users and include breaking changes and required actions. Any `feat` or `fix` pull request the model leaves out is appended under `📌 Other changes:`. (#60, @bedatty)

🧰 Maintenance:
- The contributing guide now sends external contributors to open an issue instead of a pull request, `SECURITY.md` now names tier channels as the only supported pins, and `azure/setup-helm` moves from `5.0.1` to `5.1.0`. (#58, #59, #49, @bedatty, @dependabot)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.8.6...v1.9.0)

---

## [1.8.6](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.8.6)

Fixes:
- Add only the environment variables that a chart does not render yet. (@bedatty)
- Strip only the comment span from a line, preserving the rest of the line. (@bedatty)
- Use an if statement in component_helpers to address shellcheck SC2015. (@bedatty)
- Credit a component only with the helpers it includes. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.8.5...v1.8.6)

---

## [1.8.5](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.8.5)

Fixes:
- Pin the `codeql` composites to `v4.39.3` to enhance security. (@bedatty)
- Pin the `codeql-init` and `codeql-analyze` composites to `v4.39.3` for improved security. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.8.4...v1.8.5)

---

## [1.8.4](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.8.4)

Fixes:

- Honor backslash escapes in runner-labels array members to ensure proper handling of escape sequences. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.8.3...v1.8.4)

---

## [1.8.3](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.8.3)

Improvements:

- Bump the `github-security` group across one directory with four updates. (@bedatty)
- Update `mikefarah/yq` from `4.54.1` to `4.54.3` in the utilities group across one directory. (@bedatty)
- Upgrade `docker/login-action` from `4.7.0` to `4.8.0` in the docker group across one directory. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.8.2...v1.8.3)

---

## [1.8.2](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.8.2)

Fixes:
- Ensure the Slack notification message text remains literal and add tests to verify this behavior. (@bedatty)

Improvements:
- Document that the values for Slack notifications are treated as literal text. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.8.1...v1.8.2)

---

## [1.8.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.8.1)

Fixes:
- Adjusted the version ranking logic to ensure a pre-release is ranked below its corresponding release. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.8.0...v1.8.1)

---

## [1.8.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.8.0)

Features:
- Implement a single Slack summary notification for each PR validation run. (@bedatty)
- Reorganize the run summary to list cancelled jobs last in a cancelled run. (@bedatty)
- Adjust the run summary to display summary lines first and failed jobs last. (@bedatty)
- Remove durations and omit job lists in cancelled run summaries. (@bedatty)
- Include the workflow name in the footer of the run summary. (@bedatty)
- Add a link to the run summary author’s profile. (@bedatty)
- Introduce an author header and repository footer in the run summary. (@bedatty)
- Lead the run summary with the actor's avatar and name. (@bedatty)
- Finalize the run summary layout and apply Radagast fixes. (@bedatty)
- Link the PR from the branch line in the run summary. (@bedatty)
- Display the author line in Slack-notify messages. (@bedatty)
- Render the run summary using Slack-notify's layout. (@bedatty)

Fixes:
- Attribute failures to cancellations only for late aggregation jobs. (@bedatty)
- Differentiate between gate failures and real failures in cancelled run summaries. (@bedatty)
- Exclude gates failed due to cancellations from cancelled run summaries. (@bedatty)
- Ensure real failures remain listed in cancelled run summaries. (@bedatty)
- Maintain an unfolded green run summary in Slack. (@bedatty)
- Enhance the robustness of the Slack run summary. (@bedatty)

Improvements:
- Describe the rule for handling cancelled runs in the repository's gates documentation. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.7.5...v1.8.0)

---

## [1.7.4](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.7.4)

Fixes:
- Remove the retired CodeRabbit gate and its associated inputs. (@bedatty, @fredcamaral)
- Address review findings related to the CodeRabbit gate. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.7.3...v1.7.4)

---

## [1.7.3](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.7.3)

Fixes:
- Keep registry logins off persistent runners to enhance security in Helm workflows. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.7.2...v1.7.3)

---

## [1.7.2](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.7.2)

Fixes:
- Retired the CodeRabbit integration from the shared-workflows-public. (@fredcamaral)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.7.1...v1.7.2)

---

## [1.7.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.7.1)

Fixes:
- Follow `RADAGAST_BLOCKED_AUTHORS` in the `coderabbit-gate` workflow to ensure proper handling of blocked authors. (@fredcamaral)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.7.0...v1.7.1)

---

## [1.7.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.7.0)

Features:
- Route light jobs through `LIGHT_RUNNERS`. (@bedatty)

Fixes:
- Keep public repositories off `LIGHT_RUNNERS`. (@bedatty)

Improvements:
- List runner variables without their values in the documentation. (@bedatty)
- List the organization runner types and current variable values in the documentation. (@bedatty)
- Run this repository's CI on `PUBLIC_RUNNERS`. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.6.0...v1.7.0)

---

## [1.6.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.6.0)

Features:
- Route public repositories to `PUBLIC_RUNNERS`. (@bedatty)

Improvements:
- Send this repository's own workflows through `PUBLIC_RUNNERS` as well. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.5.1...v1.6.0)

---

## [1.5.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.5.1)

Fixes:
- Accept self-hosted runner arrays with matrix labels in shared-workflows-public. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.5.0...v1.5.1)

---

## [1.5.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.5.0)

Features:
- Resolve runners through organization variables only, ensuring a more streamlined and consistent runner resolution process. (@bedatty)
- Add a check for runner labels to enhance the validation process of runner configurations. (@bedatty)

Fixes:
- Align the `codeql-action` composites with version `v4.39.1` to ensure compatibility and stability. (@bedatty)

Improvements:
- Update documentation to state the prerequisite of runner variables and provide information on the CodeQL runner. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.4.10...v1.5.0)

---

## [1.4.10](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.4.10)

Improvements:
- Bumped `rtCamp/action-slack-notify` from `2.4.0` to `2.4.1` in the notifications group. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.4.9...v1.4.10)

---

## [1.4.9](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.4.9)

Improvements:
- Bump `cycjimmy/semantic-release-action` from `8.1.3` to `8.1.4` in the release group across one directory. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.4.8...v1.4.9)

---

## [1.4.8](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.4.8)

Improvements:
- Bumped `securego/gosec` from `2.29.0` to `2.30.0` in the security-scanners group. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.4.7...v1.4.8)

---

## [1.4.7](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.4.7)

Improvements:
- Bumped the `github-security` group with four updates. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.4.6...v1.4.7)

---

## [1.4.6](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.4.6)

Improvements:
- Bump `docker/login-action` from `4.6.0` to `4.7.0` in the docker group. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.4.5...v1.4.6)

---

## [1.4.5](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.4.5)

Fixes:

- Ensure CI credentials are not included in git URLs and global git configuration to enhance security. (@bedatty)
- Implement a check to catch bare token URLs in the credential guard for improved security. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.4.4...v1.4.5)

---

## [1.4.4](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.4.4)

Fixes:

- Skip the sync process in the GitOps chart update workflow when the application is already live. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.4.3...v1.4.4)

---

## [1.4.3](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.4.3)

Fixes:
- Count renamed paths in the classifier and report cancelled runs accurately. (@fredcamaral)
- Report cancelled runs as cancelled in Slack notifications. (@fredcamaral)

Improvements:
- Update documentation to specify using merge commits and never squash. (@fredcamaral)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.4.2...v1.4.3)

---

## [1.4.2](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.4.2)

Fixes:
- Adjusted the GitOps chart update process to read the deployment matrix from the private repository. (@bedatty)

Improvements:
- Disabled CodeRabbit automation for this repository. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.4.1...v1.4.2)

---

## [1.4.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.4.1)

Fixes:
- Report both directories when a file moves between them in the changed-paths workflow. (@bedatty)

Improvements:
- Add test coverage for updating `app_version` from the dispatch payload in the helm-update-chart workflow. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.4.0...v1.4.1)

---

## [1.4.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.4.0)

Features:
- Send the update card to its own Slack channel for the `helm-update-chart` workflow. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.3.5...v1.4.0)

---

## [1.3.5](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.3.5)

Fixes:

- Refuse a component whose `values` key is missing. (@bedatty)
- Leave legacy patch failures to Severino's thread. (@bedatty)
- Announce a failed run on Slack. (@bedatty)

Tests:

- Assert exit and `appVersion` when keys are missing. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.3.4...v1.3.5)

---

## [1.3.4](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.3.4)

Fixes:

- Skip an app whose changelog already has its tag section to prevent redundant entries. (@fredcamaral)
- Record `alloy-lerian` as ignored in the deployment matrix to streamline the GitOps process. (@fredcamaral)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.3.3...v1.3.4)

---

## [1.3.3](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.3.3)

Features:

- Load the refactoring skill before proposing any change. (@bedatty)
- Point agents at the ring actions skills. (@bedatty)

Fixes:

- Correct pinned action version comments. (@bedatty)
- Map `plugin-br-sisbajud` in the deployment matrix. (@fredcamaral)
- Stop `dry_run` guidance from printing rendered secrets. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.3.2...v1.3.3)

---

## [1.3.2](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.3.2)

Fixes:

- Reuse the chart README install command in upgrade guides to ensure consistency in the documentation. (@fredcamaral)
- Keep stored release values in generated upgrade commands to maintain accurate upgrade procedures. (@fredcamaral)
- Rename the sed loop label in the upgrade-doc script to improve script clarity. (@fredcamaral)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.3.1...v1.3.2)

---

## [1.3.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.3.1)

Fixes:
- Repair the Trivy installation process to ensure proper functionality. (@fredcamaral)

Improvements:
- Remove `cs-platform` from the deployment matrix to streamline the workflow. (@fredcamaral)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.3.0...v1.3.1)

---

## [1.3.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.3.0)

Fixes:
- Reject mainline payloads that are below the chart `appVersion` in Helm. (@fredcamaral)
- Reject non-legacy payloads that are below the chart `appVersion` in the Helm update chart. (@fredcamaral)

Improvements:
- Compare versions using a single `sort -V` call in Helm. (@fredcamaral)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.2.0...v1.3.0)

---

## [1.2.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.2.0)

Features:
- Sync `go-pr-validation` and its dependencies with `v1.90.1`. (@bedatty)

Fixes:
- End grep option parsing before the Dockerfile path in `go-pr-validation`. (@bedatty)
- Run the ported test suites and remove the absent frontend reference in `go-pr-validation`. (@bedatty)
- Pass ported step values through environment variables instead of inline expressions in `go-pr-validation`. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.1.1...v1.2.0)

---

## [1.1.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.1.1)

Improvements:
- Documented tier approval gates and the process to pin by tier channel. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.1.0...v1.1.1)

---

## [1.1.0](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.1.0)

Features:
- Sync the workflows used by the helm repo with `v1.90.0`. (@bedatty)

Fixes:
- Check the Argo CD URL before updating the chart to ensure proper connectivity. (@bedatty)
- Verify the remaining secrets before publishing any changes to prevent unauthorized access. (@bedatty)

Improvements:
- Bump `actions/github-script` from `8.0.0` to `9.0.0` in the utilities group to enhance script execution capabilities. (@bedatty)
- Bump `docker/login-action` from `4.6.0` to `4.7.0` in the docker group to improve login efficiency. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.0.1...v1.1.0)

---

## [1.0.1](https://github.com/LerianStudio/shared-workflows-public/releases/tag/v1.0.1)

Improvements:
- Updated dependencies in shared-workflows-public by bumping the release group across one directory with two updates. (@bedatty)

[Compare changes](https://github.com/LerianStudio/shared-workflows-public/compare/v1.0.0...v1.0.1)

