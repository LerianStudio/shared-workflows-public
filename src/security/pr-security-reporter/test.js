// Behavioural tests for findings-advisory (maintenance lines) in the reporter and the
// `Advisory target branch` step of pr-security-scan.yml. The reporter's github-script runs
// under node with `github`/`core` stubbed, in a temp dir holding the artifacts the scanners
// really write: vulnerabilities in trivy-fs-vuln-<app>.json, secrets in their own SARIF.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync, spawnSync } = require('node:child_process');

const ROOT = path.resolve(__dirname, '..', '..', '..');
const yq = (expr, file) => execFileSync('yq', ['-r', expr, path.join(ROOT, file)], { encoding: 'utf8' });
const SCRIPT = yq('.runs.steps[] | select(.id == "report") | .with.script', 'src/security/pr-security-reporter/action.yml');
const ADVISORY_STEP = yq(
  '.jobs.security_scan.steps[] | select(.id == "advisory-branch") | .run',
  '.github/workflows/pr-security-scan.yml'
);
const APP = 'app';

async function report({ fsScan, secretSarif, dockerSarif, advisory, base = 'maintenance/midaz-9.1.x' }) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'reporter-'));
  const cwd = process.cwd();
  const saved = { ...process.env };
  try {
    fs.writeFileSync(path.join(dir, `trivy-fs-vuln-${APP}.json`), JSON.stringify(fsScan));
    if (secretSarif !== undefined) fs.writeFileSync(path.join(dir, `trivy-secret-scan-${APP}.sarif`), secretSarif);
    if (dockerSarif !== undefined) fs.writeFileSync(path.join(dir, `trivy-vulnerability-scan-docker-${APP}.sarif`), JSON.stringify(dockerSarif));
    process.chdir(dir);
    Object.assign(process.env, {
      APP_NAME: APP, ENABLE_DOCKER_SCAN: dockerSarif === undefined ? 'false' : 'true', ENABLE_HEALTH_SCORE: 'false',
      PRERELEASE_TARGET_BRANCH: base, PRERELEASE_BLOCK_BRANCHES: 'main',
      FINDINGS_ADVISORY: advisory ? 'true' : 'false',
    });
    const posted = [];
    const github = { paginate: async () => [], rest: { issues: {
      listComments: () => {}, createComment: async p => posted.push(p.body), updateComment: async p => posted.push(p.body) } } };
    const context = { serverUrl: 'https://github.com', repo: { owner: 'L', repo: 'x' }, runId: 1, issue: { number: 1 } };
    const core = { warning: m => { throw new Error(m); } };
    const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
    const result = await new AsyncFunction('github', 'context', 'core', 'require', SCRIPT)(github, context, core, require);
    const comment = posted[0];
    const rowOf = stage => comment.split('\n').find(l => l.startsWith(`| ${stage}`));
    return { outputs: JSON.parse(result), comment, fsRow: rowOf('Filesystem Scan'), imageRow: rowOf('Docker Image Scan') };
  } finally {
    process.chdir(cwd);
    process.env = saved;
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

const VULN = { Results: [{ Target: 'go.mod', Vulnerabilities: [{ PkgName: 'x', VulnerabilityID: 'CVE-2026-1', Severity: 'HIGH' }] }] };
const SECRET = JSON.stringify({ runs: [{ tool: { driver: { name: 'Trivy' } }, results: [{ ruleId: 'github-pat', level: 'error' }] }] });
const NO_SECRET = JSON.stringify({ runs: [{ tool: { driver: { name: 'Trivy' } }, results: [] }] });

test('advisory vulnerabilities are shown but do not block', async () => {
  const { outputs, comment, fsRow } = await report({ fsScan: VULN, secretSarif: NO_SECRET, advisory: true });
  assert.deepEqual(outputs, { has_findings: false, has_errors: false, advisory_findings: 1 });
  assert.match(comment, /## ✅ PR Mergeable — no blocking findings/);
  assert.equal(fsRow, '| Filesystem Scan | ⚠️ 1 finding | 🟡 No (advisory) — advisory on `maintenance/midaz-9.1.x` |');
});

test('a secret in the secret-scan SARIF keeps an advisory branch blocked', async () => {
  const { outputs, comment, fsRow } = await report({ fsScan: VULN, secretSarif: SECRET, advisory: true });
  assert.equal(outputs.has_findings, true);
  assert.match(comment, /## 🚫 PR Blocked — 1 blocking finding/);
  assert.equal(fsRow, '| Filesystem Scan | ⚠️ 1 finding | 🔴 Yes — secrets always block |');
});

test('a secret alone, with no vulnerability, blocks on an advisory branch', async () => {
  const { outputs, comment, fsRow } = await report({ fsScan: { Results: [] }, secretSarif: SECRET, advisory: true });
  assert.equal(outputs.has_findings, true);
  assert.match(comment, /## 🚫 PR Blocked — 1 blocking finding/);
  assert.equal(fsRow, '| Filesystem Scan | ⚠️ 1 finding | 🔴 Yes — secrets always block |');
});

const imageSarif = (withSecret) => ({ runs: [{
  tool: { driver: { rules: [
    { id: 'CVE-2026-97044', name: 'OsPackageVulnerability', properties: { tags: ['vulnerability', 'security', 'LOW'] } },
    ...(withSecret ? [{ id: 'github-pat', name: 'Secret', properties: { tags: ['secret', 'security', 'CRITICAL'] } }] : []),
  ] } },
  results: [
    { ruleId: 'CVE-2026-97044', level: 'note', message: { text: 'stdlib' } },
    ...(withSecret ? [{ ruleId: 'github-pat', level: 'error', message: { text: 'app/.env' } }] : []),
  ],
}] });

test('advisory image CVEs do not block', async () => {
  const { outputs, imageRow } = await report({ fsScan: { Results: [] }, secretSarif: NO_SECRET, dockerSarif: imageSarif(false), advisory: true });
  assert.equal(outputs.has_findings, false);
  assert.match(imageRow, /🟡 No \(advisory\)/);
});

test('a secret baked into the image blocks on an advisory branch', async () => {
  const { outputs, comment, imageRow } = await report({ fsScan: { Results: [] }, secretSarif: NO_SECRET, dockerSarif: imageSarif(true), advisory: true });
  assert.equal(outputs.has_findings, true);
  assert.match(comment, /## 🚫 PR Blocked — 1 blocking finding/);
  assert.match(imageRow, /🔴 Yes — secrets always block/);
});

test('an unreadable secret-scan SARIF fails closed', async () => {
  const { outputs } = await report({ fsScan: VULN, secretSarif: '{not json', advisory: true });
  assert.equal(outputs.has_findings, true);
});

test('without findings-advisory the verdict is unchanged', async () => {
  const { outputs, fsRow } = await report({ fsScan: VULN, secretSarif: NO_SECRET, advisory: false });
  assert.deepEqual(outputs, { has_findings: true, has_errors: false });
  assert.equal(fsRow, '| Filesystem Scan | ⚠️ 1 finding | 🔴 Yes |');
});

function matchBranch(base, patterns) {
  const out = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'adv-')), 'out');
  const run = spawnSync('bash', ['-c', ADVISORY_STEP], {
    env: { PATH: process.env.PATH, BASE_REF: base, PATTERNS: patterns, GITHUB_OUTPUT: out }, encoding: 'utf8' });
  assert.equal(run.status, 0, run.stderr);
  return fs.readFileSync(out, 'utf8').trim();
}

test('the default pattern covers app and chart maintenance lines only', () => {
  const def = yq('.on.workflow_call.inputs.advisory_branch_patterns.default', '.github/workflows/pr-security-scan.yml').trim();
  assert.equal(def, 'maintenance/*');
  for (const base of ['maintenance/v1.2.x', 'maintenance/midaz-9.1.x']) assert.equal(matchBranch(base, def), 'advisory=true', base);
  for (const base of ['main', 'develop', 'hotfix/maintenance', '']) assert.equal(matchBranch(base, def), 'advisory=false', base);
});

test('patterns can be listed with commas and newlines, or emptied', () => {
  assert.equal(matchBranch('release/1.x', ' maintenance/* ,\n release/* '), 'advisory=true');
  assert.equal(matchBranch('maintenance/v1.2.x', ''), 'advisory=false');
});

test('the reporter receives the flag from the step', () => {
  const wiring = yq('.jobs.security_scan.steps[] | select(.id == "post-results") | .with."findings-advisory"', '.github/workflows/pr-security-scan.yml').trim();
  assert.equal(wiring, "${{ steps.advisory-branch.outputs.advisory || 'false' }}");
});
