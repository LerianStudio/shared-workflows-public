'use strict';

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { MARKER, buildReport, loadVerdicts, run, short } = require('./report.js');

const RUN = 'https://github.com/o/r/actions/runs/1';
const ok = (chart, images = []) => ({ chart, outcome: 'success', images, missing: [], has_missing: 'false' });
const bad = (chart, images, missing) => ({ chart, outcome: 'failure', images, missing, has_missing: 'true' });
const report = (verdicts, expected, extra = {}) => buildReport({
  found: new Map(verdicts.map((v) => [v.chart, v])), expected, runUrl: RUN, ...extra,
});

function tmpVerdicts(verdicts, extraFiles = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'verdicts-'));
  for (const v of verdicts) fs.writeFileSync(path.join(dir, `${v.chart}.json`), JSON.stringify(v));
  for (const [name, content] of Object.entries(extraFiles)) fs.writeFileSync(path.join(dir, name), content);
  return dir;
}

function fakeCore() {
  const c = { outputs: {}, notices: [], warnings: [], failed: null, summaryText: '' };
  c.setOutput = (k, v) => { c.outputs[k] = v; };
  c.notice = (m) => c.notices.push(m);
  c.warning = (m) => c.warnings.push(m);
  c.setFailed = (m) => { c.failed = m; };
  c.summary = { addRaw(t) { c.summaryText += t; return this; }, async write() {} };
  return c;
}

function fakeGithub({ comments = [], failWith = null } = {}) {
  const g = { created: [], updated: [] };
  g.rest = { issues: {
    listComments: 'listComments',
    createComment: async (p) => { if (failWith) throw failWith; g.created.push(p); },
    updateComment: async (p) => { if (failWith) throw failWith; g.updated.push(p); },
  } };
  g.paginate = async () => comments;
  return g;
}

const context = (number = 7) => ({
  serverUrl: 'https://github.com', runId: 1, repo: { owner: 'o', repo: 'r' }, issue: { number },
});

test('all present reports a pass and no failures', () => {
  const r = report([ok('a', ['ghcr.io/x/a:1'])], ['a']);
  assert.deepStrictEqual(r.failed, []);
  assert.deepStrictEqual(r.missing, []);
  assert.match(r.body, /Every image referenced by 1 chart\(s\)/);
  assert.match(r.body, /\| `a` \| 1 \| all present \|/);
});

test('a missing image is named in the table and the outputs', () => {
  const r = report([bad('a', ['docker.io/lerianstudio/a:2', 'docker.io/library/nginx:1'], ['docker.io/lerianstudio/a:2']), ok('b')], ['a', 'b']);
  assert.deepStrictEqual(r.failed, ['a']);
  assert.deepStrictEqual(r.missing, ['docker.io/lerianstudio/a:2']);
  assert.match(r.body, /\*\*1 of 2 chart\(s\) did not pass\.\*\*/);
  assert.match(r.body, /\*\*missing:\*\* `lerianstudio\/a:2`/);
  assert.match(r.body, /- ❌ `lerianstudio\/a:2`/);
  assert.match(r.body, /- ✅ `nginx:1`/);
});

test('an expected chart with no verdict is reported, never omitted', () => {
  const r = report([ok('a')], ['a', 'b']);
  assert.deepStrictEqual(r.failed, ['b']);
  assert.match(r.body, /\| `b` \| 0 \| \*\*did not report\*\*/);
  assert.match(r.body, /_verification did not report_/);
});

test('a verdict for a chart outside the expected list is ignored', () => {
  const r = report([ok('a'), bad('z', ['x'], ['x'])], ['a']);
  assert.deepStrictEqual(r.failed, []);
  assert.doesNotMatch(r.body, /`z`/);
});

test('a failed step with nothing missing reads as could not verify', () => {
  const r = report([{ chart: 'a', outcome: 'failure', images: [], missing: [] }], ['a']);
  assert.match(r.body, /\*\*could not verify\*\*/);
  assert.match(r.body, /_no image references_/);
});

test('dry run: a success outcome that names a missing image still fails the report', () => {
  const r = report([{ chart: 'a', outcome: 'success', images: ['x'], missing: ['x'] }], ['a'], { dryRun: true });
  assert.deepStrictEqual(r.failed, ['a']);
  assert.match(r.body, /Dry run/);
});

test('no charts in scope produces no body', () => {
  const r = report([], []);
  assert.strictEqual(r.body, '');
});

test('backticks and pipes in a field cannot break out of the code span or cell', () => {
  const r = report([bad('a', ['x`y|z'], ['x`y|z'])], ['a']);
  assert.match(r.body, /`xyz`/);
  assert.doesNotMatch(r.body, /x`y/);
});

test('short strips docker.io prefixes only', () => {
  assert.strictEqual(short('docker.io/library/nginx:1'), 'nginx:1');
  assert.strictEqual(short('docker.io/lerianstudio/a:1'), 'lerianstudio/a:1');
  assert.strictEqual(short('ghcr.io/lerianstudio/a:1'), 'ghcr.io/lerianstudio/a:1');
});

test('loadVerdicts skips unreadable files and a missing directory', () => {
  const dir = tmpVerdicts([ok('a')], { 'broken.json': '{', 'note.txt': 'x' });
  assert.deepStrictEqual([...loadVerdicts(dir).keys()], ['a']);
  assert.strictEqual(loadVerdicts(path.join(dir, 'nope')).size, 0);
});

test('run comments once with the marker and sets outputs', async () => {
  const dir = tmpVerdicts([bad('a', ['x'], ['x'])]);
  const core = fakeCore();
  const github = fakeGithub();
  await run({ github, context: context(), core, env: { EXPECTED: '["a"]', VERDICTS_DIR: dir, CAN_COMMENT: 'true' } });
  assert.strictEqual(github.created.length, 1);
  assert.ok(github.created[0].body.startsWith(MARKER));
  assert.strictEqual(core.outputs.missing, '["x"]');
  assert.strictEqual(core.outputs['failed-charts'], '["a"]');
  assert.strictEqual(core.outputs['has-failures'], 'true');
  assert.match(core.summaryText, /Chart image references/);
});

test('run updates the existing marked comment instead of creating one', async () => {
  const dir = tmpVerdicts([ok('a')]);
  const github = fakeGithub({ comments: [{ id: 3, body: 'other' }, { id: 9, body: `${MARKER}\nold` }] });
  await run({ github, context: context(), core: fakeCore(), env: { EXPECTED: '["a"]', VERDICTS_DIR: dir, CAN_COMMENT: 'true' } });
  assert.strictEqual(github.created.length, 0);
  assert.strictEqual(github.updated[0].comment_id, 9);
});

test('run without comment permission writes only the summary', async () => {
  const dir = tmpVerdicts([ok('a')]);
  const core = fakeCore();
  const github = fakeGithub();
  await run({ github, context: context(), core, env: { EXPECTED: '["a"]', VERDICTS_DIR: dir, CAN_COMMENT: 'false' } });
  assert.strictEqual(github.created.length + github.updated.length, 0);
  assert.match(core.summaryText, /all present/);
});

test('a comment API failure is a warning, not a failure', async () => {
  const dir = tmpVerdicts([ok('a')]);
  const core = fakeCore();
  const err = Object.assign(new Error('Resource not accessible by integration'), { status: 403 });
  await run({ github: fakeGithub({ failWith: err }), context: context(), core, env: { EXPECTED: '["a"]', VERDICTS_DIR: dir, CAN_COMMENT: 'true' } });
  assert.strictEqual(core.failed, null);
  assert.match(core.warnings[0], /403/);
});

test('a malformed expected list fails the step', async () => {
  const core = fakeCore();
  await run({ github: fakeGithub(), context: context(), core, env: { EXPECTED: 'nope' } });
  assert.match(core.failed, /JSON array/);
});

test('no charts in scope sets empty outputs and says so', async () => {
  const core = fakeCore();
  await run({ github: fakeGithub(), context: context(), core, env: { EXPECTED: '[]', VERDICTS_DIR: '/nonexistent' } });
  assert.strictEqual(core.outputs.missing, '[]');
  assert.strictEqual(core.outputs['has-failures'], 'false');
  assert.match(core.notices[0], /No charts in scope/);
});
