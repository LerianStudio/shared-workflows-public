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
const DEFAULT_AUTHOR = 'github-actions[bot]';

const list = (v) => (Array.isArray(v) ? v.filter((x) => typeof x === 'string') : []);

// Backticks would close the code span a reference is rendered in, and a pipe
// would split the table cell; neither belongs in an image reference.
const code = (s) => '`' + String(s).replace(/[`|\r\n]/g, '') + '`';

const short = (ref) => ref.replace(/^docker\.io\/library\//, '').replace(/^docker\.io\//, '');

// One verdict per chart, named <chart>.json after the chart it describes. A file
// whose name disagrees with its `chart`, or a second verdict for the same chart,
// is refused and the chart reported as conflicting: picking either one would let
// whichever sorts last decide the result.
function loadVerdicts(dir) {
  const found = new Map();
  const conflicts = new Set();
  if (!fs.existsSync(dir)) return { found, conflicts };
  for (const f of fs.readdirSync(dir).filter((n) => n.endsWith('.json')).sort()) {
    let v;
    try {
      v = JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8'));
    } catch {
      continue; // an unreadable verdict reports as "did not report" below
    }
    if (!v || typeof v.chart !== 'string') continue;
    if (f !== `${v.chart}.json` || found.has(v.chart)) {
      conflicts.add(v.chart);
      continue;
    }
    found.set(v.chart, v);
  }
  for (const chart of conflicts) found.delete(chart);
  return { found, conflicts };
}

// Every reference falls in exactly one bucket. Only a reference the composite
// listed as `present` is shown as verified; anything it rendered but did not
// confirm (an inconclusive answer, a reference outside the allowlist, or a
// verdict from a composite that predates the `present` output) is unverified.
function classify(v) {
  const missing = new Set(list(v.missing));
  const present = new Set(list(v.present));
  const skipped = new Set(list(v.skipped));
  const rows = list(v.images).map((ref) => {
    if (missing.has(ref)) return { ref, state: 'missing' };
    if (present.has(ref)) return { ref, state: 'present' };
    if (skipped.has(ref)) return { ref, state: 'skipped' };
    return { ref, state: 'unverified' };
  });
  const count = (state) => rows.filter((r) => r.state === state).length;
  return { rows, present: count('present'), unverified: count('unverified'), skipped: count('skipped') };
}

const ICON = { present: '✅', missing: '❌', unverified: '⚠️', skipped: '⏭️' };
const NOTE = { present: '', missing: '', unverified: ' — could not verify', skipped: ' — not checked (outside allowlist)' };

// A chart passes only when its verification step succeeded AND it named nothing
// missing. The second half matters under dry_run, where the composite reports
// absent images without failing, so `outcome` alone would read as a pass.
const passed = (v) => v.outcome === 'success' && list(v.missing).length === 0;

function buildReport({ found, conflicts = new Set(), expected, runUrl, dryRun = false }) {
  // A matrix job can die before it uploads anything — checkout, setup, login and
  // the verdict step all come first. Reporting only what arrived would let a run
  // where half the charts never ran announce that everything passed, so the
  // expected list drives the table and anything absent is reported as unverified
  // rather than omitted.
  const verdicts = [...new Set(list(expected))]
    .map((chart) => {
      if (conflicts.has(chart)) return { chart, outcome: 'conflict', images: [], missing: [] };
      return found.get(chart) || { chart, outcome: 'missing-artifact', images: [], missing: [] };
    })
    .sort((a, b) => a.chart.localeCompare(b.chart));

  const failed = verdicts.filter((v) => !passed(v));
  const missing = [...new Set(verdicts.flatMap((v) => list(v.missing)))].sort();

  if (verdicts.length === 0) {
    return { body: '', verdicts, failed: [], missing: [] };
  }

  const classified = new Map(verdicts.map((v) => [v.chart, classify(v)]));
  const unconfirmed = [...classified.values()].reduce((n, c) => n + c.unverified + c.skipped, 0);

  let body = '## Chart image references\n\n';
  if (dryRun) {
    body += '> **Dry run:** the verdicts below are reported, not enforced.\n\n';
  }
  if (failed.length > 0) {
    body += `**${failed.length} of ${verdicts.length} chart(s) did not pass.** `
      + 'A chart published while it points at an image that does not exist '
      + 'installs into `ImagePullBackOff`.\n\n';
  } else if (unconfirmed > 0) {
    body += `No chart in this pull request references an image confirmed missing, but ${unconfirmed} `
      + 'reference(s) were not verified (inconclusive registry answer, or outside the allowlist).\n\n';
  } else {
    body += `Every image referenced by ${verdicts.length} chart(s) in this pull request exists in its registry.\n\n`;
  }

  body += '| chart | verified | verdict |\n|---|---|---|\n';
  for (const v of verdicts) {
    const c = classified.get(v.chart);
    const gone = list(v.missing);
    let verdict;
    if (v.outcome === 'conflict') verdict = '**conflicting verdicts** — more than one verdict claimed this chart';
    else if (v.outcome === 'missing-artifact') verdict = '**did not report** — the job failed before recording a verdict';
    else if (gone.length) verdict = `**missing:** ${gone.map((r) => code(short(r))).join(', ')}`;
    else if (!passed(v)) verdict = '**could not verify** — see the run log';
    else {
      const extra = [];
      if (c.unverified) extra.push(`${c.unverified} unverified`);
      if (c.skipped) extra.push(`${c.skipped} skipped`);
      verdict = extra.length ? `none missing; ${extra.join(', ')}` : 'all present';
    }
    body += `| ${code(v.chart)} | ${c.present} of ${c.rows.length} | ${verdict} |\n`;
  }

  body += '\n<details><summary>Every reference checked</summary>\n\n';
  for (const v of verdicts) {
    body += `**${code(v.chart)}**\n\n`;
    const { rows } = classified.get(v.chart);
    body += rows.length
      ? rows.map((r) => `- ${ICON[r.state]} ${code(short(r.ref))}${NOTE[r.state]}`).join('\n') + '\n\n'
      // An empty list means two different things, and conflating them is how a
      // job that never ran reads as a chart with nothing to check.
      : v.outcome === 'missing-artifact' || v.outcome === 'conflict'
        ? '_verification did not report_\n\n'
        : '_no image references_\n\n';
  }
  body += '</details>\n\n';
  body += `---\n<sub>🖼️ [View full logs](${runUrl})</sub>\n`;

  return { body, verdicts, failed: failed.map((v) => v.chart), missing };
}

// The sticky comment is the one carrying the marker AND written by the identity
// posting now. Anyone can paste the marker into a comment; matching on it alone
// would have this workflow overwrite, or fail on, a comment it did not write.
async function upsertComment({ github, context, body, author = DEFAULT_AUTHOR }) {
  const { owner, repo } = context.repo;
  const issue_number = context.issue.number;
  const marked = `${MARKER}\n${body}`;
  const comments = await github.paginate(github.rest.issues.listComments, {
    owner, repo, issue_number, per_page: 100,
  });
  const existing = comments.find((c) => c.body?.includes(MARKER) && c.user?.login === author);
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
  const { found, conflicts } = loadVerdicts(env.VERDICTS_DIR || 'verdicts');
  for (const chart of conflicts) {
    core.warning(`Conflicting verdicts for ${chart}: refused, the chart is reported as not passing`);
  }
  const report = buildReport({ found, conflicts, expected, runUrl, dryRun: env.DRY_RUN === 'true' });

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
    await upsertComment({ github, context, body: report.body, author: env.COMMENT_AUTHOR || DEFAULT_AUTHOR });
  } catch (err) {
    core.warning(`Could not comment on the pull request (${err.status || 'error'}: ${err.message}); the table is in the run summary`);
  }
}

module.exports = { MARKER, buildReport, classify, loadVerdicts, run, short };
