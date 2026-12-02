'use strict';

// Builds the "Chart image references" matrix from the per-chart verdicts the
// helm-image-refs workflow uploads, writes it to the run summary, and keeps one
// comment on the pull request up to date with it.
//
// The verdict files are written by the workflow's own verify job, but on a pull
// request that job ran the pull request's chart, so every field is treated as
// data: parsed as JSON, never evaluated, and rendered only inside code spans.

const fs = require('node:fs');
const path = require('node:path');

const MARKER = '<!-- chart-image-refs -->';

const list = (v) => (Array.isArray(v) ? v.filter((x) => typeof x === 'string') : []);

// Backticks would close the code span a reference is rendered in, and a pipe
// would split the table cell; neither belongs in an image reference.
const code = (s) => '`' + String(s).replace(/[`|\r\n]/g, '') + '`';

const short = (ref) => ref.replace(/^docker\.io\/library\//, '').replace(/^docker\.io\//, '');

function loadVerdicts(dir) {
  const found = new Map();
  if (!fs.existsSync(dir)) return found;
  for (const f of fs.readdirSync(dir).filter((n) => n.endsWith('.json')).sort()) {
    let v;
    try {
      v = JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8'));
    } catch {
      continue; // an unreadable verdict reports as "did not report" below
    }
    if (v && typeof v.chart === 'string') found.set(v.chart, v);
  }
  return found;
}

// A chart passes only when its verification step succeeded AND it named nothing
// missing. The second half matters under dry_run, where the composite reports
// absent images without failing, so `outcome` alone would read as a pass.
const passed = (v) => v.outcome === 'success' && list(v.missing).length === 0;

function buildReport({ found, expected, runUrl, dryRun = false }) {
  // A matrix job can die before it uploads anything — checkout, setup, login and
  // the verdict step all come first. Reporting only what arrived would let a run
  // where half the charts never ran announce that everything passed, so the
  // expected list drives the table and anything absent is reported as unverified
  // rather than omitted.
  const verdicts = [...new Set(list(expected))]
    .map((chart) => found.get(chart) || {
      chart, outcome: 'missing-artifact', images: [], missing: [], has_missing: 'unknown',
    })
    .sort((a, b) => a.chart.localeCompare(b.chart));

  const failed = verdicts.filter((v) => !passed(v));
  const missing = [...new Set(verdicts.flatMap((v) => list(v.missing)))].sort();

  if (verdicts.length === 0) {
    return { body: '', verdicts, failed: [], missing: [] };
  }

  let body = '## Chart image references\n\n';
  if (dryRun) {
    body += '> **Dry run:** the verdicts below are reported, not enforced.\n\n';
  }
  body += failed.length === 0
    ? `Every image referenced by ${verdicts.length} chart(s) in this pull request exists in its registry.\n\n`
    : `**${failed.length} of ${verdicts.length} chart(s) did not pass.** `
      + 'A chart published while it points at an image that does not exist '
      + 'installs into `ImagePullBackOff`.\n\n';

  body += '| chart | verified | verdict |\n|---|---|---|\n';
  for (const v of verdicts) {
    const gone = list(v.missing);
    let verdict;
    if (passed(v)) verdict = 'all present';
    else if (v.outcome === 'missing-artifact') verdict = '**did not report** — the job failed before recording a verdict';
    else if (gone.length) verdict = `**missing:** ${gone.map((r) => code(short(r))).join(', ')}`;
    else verdict = '**could not verify** — see the run log';
    body += `| ${code(v.chart)} | ${list(v.images).length} | ${verdict} |\n`;
  }

  body += '\n<details><summary>Every reference checked</summary>\n\n';
  for (const v of verdicts) {
    body += `**${code(v.chart)}**\n\n`;
    const imgs = list(v.images);
    const gone = new Set(list(v.missing));
    body += imgs.length
      ? imgs.map((r) => `- ${gone.has(r) ? '❌' : '✅'} ${code(short(r))}`).join('\n') + '\n\n'
      // An empty list means two different things, and conflating them is how a
      // job that never ran reads as a chart with nothing to check.
      : v.outcome === 'missing-artifact'
        ? '_verification did not report_\n\n'
        : '_no image references_\n\n';
  }
  body += '</details>\n\n';
  body += `---\n<sub>🖼️ [View full logs](${runUrl})</sub>\n`;

  return { body, verdicts, failed: failed.map((v) => v.chart), missing };
}

async function upsertComment({ github, context, body }) {
  const { owner, repo } = context.repo;
  const issue_number = context.issue.number;
  const marked = `${MARKER}\n${body}`;
  const comments = await github.paginate(github.rest.issues.listComments, {
    owner, repo, issue_number, per_page: 100,
  });
  const existing = comments.find((c) => c.body?.includes(MARKER));
  if (existing) {
    await github.rest.issues.updateComment({ owner, repo, comment_id: existing.id, body: marked });
  } else {
    await github.rest.issues.createComment({ owner, repo, issue_number, body: marked });
  }
}

async function run({ github, context, core, env = process.env }) {
  let expected;
  try {
    expected = JSON.parse(env.EXPECTED || '[]');
  } catch {
    core.setFailed('expected is not a JSON array of chart names');
    return;
  }
  const runUrl = `${context.serverUrl}/${context.repo.owner}/${context.repo.repo}/actions/runs/${context.runId}`;
  const report = buildReport({
    found: loadVerdicts(env.VERDICTS_DIR || 'verdicts'),
    expected,
    runUrl,
    dryRun: env.DRY_RUN === 'true',
  });

  core.setOutput('missing', JSON.stringify(report.missing));
  core.setOutput('failed-charts', JSON.stringify(report.failed));
  core.setOutput('has-failures', report.failed.length > 0 ? 'true' : 'false');

  if (report.verdicts.length === 0) {
    core.notice('No charts in scope — nothing to report');
    return;
  }

  // The table always goes to the run summary, so the result is readable even when
  // it cannot be posted.
  await core.summary.addRaw(report.body).write();

  if (env.CAN_COMMENT !== 'true') {
    core.notice('Not commenting (disabled, fork, or Dependabot): the table is in the run summary');
    return;
  }
  if (!context.issue.number) {
    core.notice('No pull request in this event: the table is in the run summary');
    return;
  }

  // The comment is a convenience; the gate job is what blocks the merge and it
  // does not depend on this one. A failure here is annotated, not fatal.
  try {
    await upsertComment({ github, context, body: report.body });
  } catch (err) {
    core.warning(`Could not comment on the pull request (${err.status || 'error'}: ${err.message}); the table is in the run summary`);
  }
}

module.exports = { MARKER, buildReport, loadVerdicts, run, short };
