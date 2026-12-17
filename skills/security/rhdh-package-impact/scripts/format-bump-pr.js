#!/usr/bin/env node
/*
 * Copyright Red Hat, Inc.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

import { createRequire } from 'module';
import { existsSync } from 'fs';
import { readFile } from 'fs/promises';
import { resolve as resolvePath } from 'path';
import { fileURLToPath } from 'url';

import {
  advisoriesStillOpen,
  compactAlerts,
  formatAdvisoryId,
  formatRemainingLabel,
  leftoverVersions,
} from './cve-version-status.js';

function usage() {
  console.error(
    [
      'Usage: format-bump-pr.js [options] [bump.json]',
      '',
      'Reads bump-workspace-packages.js --json (file, or stdin) and prints PR',
      'markdown: Fully fixed / Partial leftovers / Unchanged tables.',
      'Partial leftovers rows include a CVEs remaining column.',
      '',
      'Skipped denylist packages (@backstage/* / @backstage-community/*) are omitted.',
      '',
      'Options:',
      '  --with-title        Print markdown title then body',
      '  --title             Print title only',
      '  --base <branch>     Override base branch for the title (default: main;',
      '                      also read from bump JSON `base` when omitted)',
      '  -h, --help           Show this help',
      '',
      'Examples:',
      '  node bump-workspace-packages.js --repo-root /path/to/plugins-repo WS --json \\',
      '    | node format-bump-pr.js',
      '  node format-bump-pr.js --with-title --base release-1.10 bump.json',
    ].join('\n'),
  );
}

function parseArgs(argv) {
  const flags = new Set();
  const options = { base: undefined };
  const positional = [];

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--title') {
      flags.add('title');
    } else if (arg === '--with-title') {
      flags.add('with-title');
    } else if (arg === '--base') {
      options.base = argv[++i];
      if (!options.base) {
        throw new Error('--base requires a branch name');
      }
    } else if (arg === '-h' || arg === '--help') {
      flags.add('help');
    } else if (arg.startsWith('-')) {
      throw new Error('Unknown option: ' + arg);
    } else {
      positional.push(arg);
    }
  }

  return { flags, options, positional };
}

function loadSemver(repoRoot) {
  if (!repoRoot) {
    throw new Error('bump JSON is missing repoRoot; cannot load semver');
  }
  const require = createRequire(resolvePath(repoRoot, 'package.json'));
  try {
    return require('semver');
  } catch {
    try {
      return require(resolvePath(repoRoot, 'node_modules/semver/index.js'));
    } catch {
      throw new Error(
        'semver package not found in repo checkout; run yarn install at repo root',
      );
    }
  }
}

async function readInput(filePath) {
  if (filePath && filePath !== '-') {
    return readFile(resolvePath(filePath), 'utf8');
  }
  if (process.stdin.isTTY) {
    usage();
    process.exit(1);
  }
  const chunks = [];
  for await (const chunk of process.stdin) {
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString('utf8');
}

function escapeMarkdownCell(value) {
  return String(value ?? '')
    .replace(/\|/g, '\\|')
    .replace(/\n/g, ' ');
}

function markdownTable(headers, rows) {
  const lines = [
    '| ' + headers.join(' | ') + ' |',
    '| ' + headers.map(() => '---').join(' | ') + ' |',
  ];
  for (const row of rows) {
    lines.push('| ' + row.map(escapeMarkdownCell).join(' | ') + ' |');
  }
  return lines.join('\n');
}

function printMarkdownTable(headers, rows) {
  console.log(markdownTable(headers, rows));
}

function versionsCell(versions) {
  return (versions || []).join(', ') || '-';
}

/**
 * PR titles for main stay conventional-commit style. Release bases get a
 * "[release-X.Y] " prefix (release-1.10 Dependabot bump convention).
 */
export function prTitle(workspace, layoutKind, base) {
  const release =
    base && /^release-\d+\.\d+/.test(base)
      ? base.match(/^release-\d+\.\d+/)[0]
      : null;
  const releasePrefix = release ? '[' + release + '] ' : '';
  if (layoutKind === 'rhdh-core' || workspace === 'rhdh' || workspace === '.') {
    return releasePrefix + 'fix(deps): bump yarn.lock packages for Dependabot CVEs';
  }
  return (
    releasePrefix + 'fix(' + workspace + '): bump yarn.lock packages for Dependabot CVEs'
  );
}

function remainingForRow(row, semver) {
  if (Array.isArray(row.remaining) && row.remaining.length) {
    return row.remaining;
  }
  return leftoverVersions(semver, row.alerts || [], row.versionsAfter || []);
}

function remainingCell(row, semver) {
  // Always show CVE leftover context (e.g. "needs 10.4.16"), not yarn stderr.
  // yarnError stays on bump JSON for debugging; bump script logs failures to stderr.
  return formatRemainingLabel({
    semver,
    versionsBefore: row.versionsBefore,
    versionsAfter: row.versionsAfter,
    remaining: remainingForRow(row, semver),
    firstPatched: row.firstPatched,
  });
}

function cvesClearedCell(row) {
  const alerts = row.alerts || [];
  const labels = (row.cvesFixed || []).map(id => formatAdvisoryId(id, alerts));
  return labels.join(', ') || '-';
}

function cvesRemainingIds(row, semver) {
  const alerts = row.alerts || [];
  if (semver && alerts.length) {
    return advisoriesStillOpen(semver, alerts, row.versionsAfter || []);
  }
  if (Array.isArray(row.cvesRemaining)) {
    return row.cvesRemaining;
  }
  const fixed = new Set(row.cvesFixed || []);
  return (row.openCves || []).filter(id => id && !fixed.has(id));
}

function cvesRemainingCell(row, semver) {
  const alerts = row.alerts || [];
  const labels = cvesRemainingIds(row, semver).map(id =>
    formatAdvisoryId(id, alerts),
  );
  return labels.join(', ') || '-';
}

function versionsMoved(row) {
  const before = row.versionsBefore || [];
  const after = row.versionsAfter || [];
  if (before.length !== after.length) {
    return true;
  }
  return before.some((version, i) => version !== after[i]);
}

function isFullyFixed(row, semver) {
  if (row.status === 'fixed') {
    return true;
  }
  if (row.status === 'updated') {
    return remainingForRow(row, semver).length === 0;
  }
  return false;
}

function isPartialLeftover(row, semver) {
  if (isFullyFixed(row, semver) || row.status === 'error') {
    return false;
  }
  if (row.status === 'partial') {
    return true;
  }
  if (row.status === 'updated') {
    return remainingForRow(row, semver).length > 0;
  }
  return versionsMoved(row) && remainingForRow(row, semver).length > 0;
}

function isUnchangedLeftover(row, semver) {
  if (isFullyFixed(row, semver) || isPartialLeftover(row, semver)) {
    return false;
  }
  if (row.status === 'unchanged' || row.status === 'error') {
    return true;
  }
  return !versionsMoved(row) && remainingForRow(row, semver).length > 0;
}

function leftoverTableRows(rows, semver) {
  return rows.map(row => [
    row.package,
    versionsCell(row.versionsBefore),
    versionsCell(row.versionsAfter),
    remainingCell(row, semver),
  ]);
}

function partialTableRows(rows, semver) {
  return rows.map(row => [
    row.package,
    versionsCell(row.versionsBefore),
    versionsCell(row.versionsAfter),
    remainingCell(row, semver),
    cvesRemainingCell(row, semver),
  ]);
}

function sectionMarkdown(heading, headers, rows) {
  if (!rows.length) {
    return '## ' + heading + '\n\nNone.';
  }
  return '## ' + heading + '\n\n' + markdownTable(headers, rows);
}

function printSection(heading, headers, rows) {
  console.log(sectionMarkdown(heading, headers, rows));
}

/**
 * Summary bullets when an allowlisted ancestor bump edited package.json files.
 */
export function ancestorManifestSummaryNotes(rows) {
  return (rows || [])
    .filter(
      row =>
        row.ancestorAuto &&
        Array.isArray(row.ancestorManifestPathsChanged) &&
        row.ancestorManifestPathsChanged.length,
    )
    .map(row => {
      const parents = Array.isArray(row.ancestorAttemptedParents)
        ? row.ancestorAttemptedParents.join(', ')
        : '';
      const count = row.ancestorManifestPathsChanged.length;
      return (
        '- Ancestor bump for `' +
        row.package +
        '` edited ' +
        count +
        ' package.json' +
        (count === 1 ? '' : 's') +
        (parents ? ' (parents: ' + parents + ')' : '') +
        '.'
      );
    });
}

/**
 * Build the Fully fixed / Partial leftovers / Unchanged markdown body for tests
 * and callers that do not want to spawn the CLI.
 *
 * @param {{ results?: object[] }} output
 * @param {object | null} semver
 * @returns {string}
 */
export function formatBumpPrBody(output, semver = null) {
  const rows = (output.results || [])
    .filter(row => row.status !== 'skipped' && row.status !== 'dry-run')
    .map(row => ({
      ...row,
      alerts: compactAlerts(row.alerts),
    }));
  const fullyFixed = rows.filter(row => isFullyFixed(row, semver));
  const partial = rows.filter(row => isPartialLeftover(row, semver));
  const unchanged = rows.filter(row => isUnchangedLeftover(row, semver));
  return [
    sectionMarkdown(
      'Fully fixed',
      ['package', 'before', 'after', 'CVEs cleared'],
      fullyFixed.map(row => [
        row.package,
        versionsCell(row.versionsBefore),
        versionsCell(row.versionsAfter),
        cvesClearedCell(row),
      ]),
    ),
    sectionMarkdown(
      'Partial leftovers',
      ['package', 'before', 'after', 'remaining', 'CVEs remaining'],
      partialTableRows(partial, semver),
    ),
    sectionMarkdown(
      'Unchanged',
      ['package', 'before', 'after', 'remaining'],
      leftoverTableRows(unchanged, semver),
    ),
  ].join('\n\n');
}

async function main() {
  const { flags, options, positional } = parseArgs(process.argv.slice(2));
  if (flags.has('help')) {
    usage();
    process.exit(0);
  }
  if (positional.length > 1) {
    usage();
    process.exit(1);
  }

  const raw = await readInput(positional[0]);
  let output;
  try {
    output = JSON.parse(raw);
  } catch {
    throw new Error('input is not valid JSON from bump-workspace-packages.js --json');
  }
  if (!output || !Array.isArray(output.results)) {
    throw new Error('JSON is missing results[]; expected bump-workspace-packages.js --json');
  }

  const workspace = output.workspace || 'workspace';
  const layoutKind = output.layout;
  const lockfileRel =
    output.lockfileRel ||
    (layoutKind === 'rhdh-core' ? 'yarn.lock' : 'workspaces/' + workspace);
  const base = options.base || output.base || null;
  const title = prTitle(workspace, layoutKind, base);

  if (flags.has('title')) {
    console.log(title);
    return;
  }

  let semver = null;
  const repoRoot = output.repoRoot;
  if (repoRoot && existsSync(resolvePath(repoRoot, 'package.json'))) {
    semver = loadSemver(repoRoot);
  }

  const rows = output.results
    .filter(row => row.status !== 'skipped' && row.status !== 'dry-run')
    .map(row => ({
      ...row,
      alerts: compactAlerts(row.alerts),
    }));

  const fullyFixed = rows.filter(row => isFullyFixed(row, semver));
  const partial = rows.filter(row => isPartialLeftover(row, semver));
  const unchanged = rows.filter(row => isUnchangedLeftover(row, semver));

  if (flags.has('with-title')) {
    console.log(title);
    console.log('');
  }

  console.log('## Summary');
  console.log('');
  const skipDedupe =
    output.dedupeRequested === false ||
    (output.dedupeRequested == null && output.layout === 'rhdh-core');
  const installTail = skipDedupe
    ? 'then `yarn install` (no `yarn dedupe`; rhdh-core default).'
    : 'then `yarn install` and `yarn dedupe`.';
  console.log(
    '- `yarn up -R` on `' +
      lockfileRel +
      '` for open Dependabot alert packages, ' +
      installTail,
  );
  if (output.dualLockfile?.enabled) {
    const attempted = output.dualLockfile.bump?.attempted || [];
    const attemptedNote = attempted.length
      ? ' (' + attempted.join(', ') + ')'
      : '';
    console.log(
      '- release-1.10 dual lockfile: also `yarn up -R` under `dynamic-plugins/yarn.lock` for the same Dependabot package list' +
        attemptedNote +
        ' (no dedupe; REMOVE WHEN release-1.10 EOL).',
    );
  }
  const pairAdded = Array.isArray(output.reactRouterPairAdded)
    ? output.reactRouterPairAdded
    : [];
  if (pairAdded.length || output.reactRouterPairAlign?.aligned) {
    const included = pairAdded.length
      ? '; auto-included ' + pairAdded.join(', ')
      : '';
    const aligned = output.reactRouterPairAlign?.aligned
      ? '; aligned via yarn set resolution'
      : '';
    console.log(
      '- Keep `react-router` / `react-router-dom` on the same patch (co-bump' +
        included +
        aligned +
        ').',
    );
  }
  for (const note of ancestorManifestSummaryNotes(rows)) {
    console.log(note);
  }
  console.log('');

  printSection(
    'Fully fixed',
    ['package', 'before', 'after', 'CVEs cleared'],
    fullyFixed.map(row => [
      row.package,
      versionsCell(row.versionsBefore),
      versionsCell(row.versionsAfter),
      cvesClearedCell(row),
    ]),
  );
  console.log('');
  printSection(
    'Partial leftovers',
    ['package', 'before', 'after', 'remaining', 'CVEs remaining'],
    partialTableRows(partial, semver),
  );
  console.log('');
  printSection(
    'Unchanged',
    ['package', 'before', 'after', 'remaining'],
    leftoverTableRows(unchanged, semver),
  );
}

const isMain =
  process.argv[1] &&
  resolvePath(fileURLToPath(import.meta.url)) === resolvePath(process.argv[1]);

if (isMain) {
  main().catch(error => {
    console.error('Error: ' + error.message);
    process.exit(1);
  });
}
