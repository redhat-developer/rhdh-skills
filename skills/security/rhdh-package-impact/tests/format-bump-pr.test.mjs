import assert from 'node:assert/strict';
import { dirname, resolve } from 'node:path';
import { describe, it } from 'node:test';
import { fileURLToPath } from 'node:url';

const scripts = resolve(dirname(fileURLToPath(import.meta.url)), '../scripts');
const { advisoriesStillOpen } = await import(
  resolve(scripts, 'cve-version-status.js')
);
const { ancestorManifestSummaryNotes, formatBumpPrBody } = await import(
  resolve(scripts, 'format-bump-pr.js')
);

function makeSemver() {
  const coerce = v => {
    const m = String(v).match(/^(\d+)\.(\d+)\.(\d+)/);
    return m ? { version: m[1] + '.' + m[2] + '.' + m[3] } : null;
  };
  const parts = v => coerce(v).version.split('.').map(Number);
  const cmp = (a, b) => {
    const pa = parts(a);
    const pb = parts(b);
    for (let i = 0; i < 3; i += 1) {
      if (pa[i] !== pb[i]) return pa[i] - pb[i];
    }
    return 0;
  };
  return {
    coerce,
    gte: (a, b) => cmp(a, b) >= 0,
    major: v => parts(v)[0],
    satisfies(v, range) {
      const version = coerce(v)?.version;
      if (!version) return false;
      return String(range)
        .split(/\s+/)
        .filter(Boolean)
        .every(clause => {
          const m = clause.match(/^(<=|>=|<|>)(\d+\.\d+\.\d+)$/);
          if (!m) return false;
          const delta = cmp(version, m[2]);
          if (m[1] === '<') return delta < 0;
          if (m[1] === '<=') return delta <= 0;
          if (m[1] === '>') return delta > 0;
          return delta >= 0;
        });
    },
  };
}

function section(body, heading) {
  const match = body.match(
    new RegExp('## ' + heading + '\\n([\\s\\S]*?)(?=\\n## |$)'),
  );
  return match ? match[1] : '';
}

describe('advisoriesStillOpen', () => {
  it('keeps advisories that still match a resolved version', () => {
    const semver = makeSemver();
    const alerts = [
      {
        ghsa: 'GHSA-aaaa-bbbb-cccc',
        cve: 'CVE-2026-111111',
        vulnerableRange: '<10.2.4',
        firstPatched: '10.2.4',
      },
      {
        ghsa: 'GHSA-dddd-eeee-ffff',
        cve: 'CVE-2026-222222',
        vulnerableRange: '>=11.0.0 <11.0.10',
        firstPatched: '11.0.10',
      },
    ];
    assert.deepEqual(
      advisoriesStillOpen(semver, alerts, ['10.2.3', '11.0.10']),
      ['CVE-2026-111111'],
    );
  });

  it('uses the GHSA id when the alert has no CVE', () => {
    const semver = makeSemver();
    assert.deepEqual(
      advisoriesStillOpen(
        semver,
        [{ ghsa: 'GHSA-only-0000-xxxx', cve: null, vulnerableRange: '<9.0.6' }],
        ['9.0.5'],
      ),
      ['GHSA-only-0000-xxxx'],
    );
  });
});

describe('format-bump-pr Partial leftovers', () => {
  it('prints still-open CVE ids on the partial row and leaves other tables alone', () => {
    // Omit semver (same as CLI when repoRoot is absent) so the formatter uses
    // the bump JSON's cvesRemaining / openCves fields.
    const body = formatBumpPrBody({
      workspace: 'orchestrator',
      results: [
        {
          package: 'minimatch',
          status: 'partial',
          versionsBefore: ['10.2.3', '11.0.8'],
          versionsAfter: ['10.2.3', '11.0.10'],
          remaining: ['10.2.3'],
          cvesRemaining: ['CVE-2026-111111'],
          cvesFixed: ['CVE-2026-222222'],
          openCves: ['CVE-2026-111111', 'CVE-2026-222222'],
          alerts: [
            {
              ghsa: 'GHSA-aaaa-bbbb-cccc',
              cve: 'CVE-2026-111111',
            },
          ],
        },
        {
          package: 'ip-address',
          status: 'partial',
          versionsBefore: ['9.0.5'],
          versionsAfter: ['9.0.5', '10.7.7'],
          remaining: ['9.0.5'],
          openCves: ['GHSA-only-0000-xxxx'],
          cvesFixed: [],
          alerts: [{ ghsa: 'GHSA-only-0000-xxxx', cve: null }],
        },
        {
          package: 'undici',
          status: 'unchanged',
          versionsBefore: ['7.29.0'],
          versionsAfter: ['7.29.0'],
          remaining: ['7.29.0'],
          cvesRemaining: ['CVE-2026-333333'],
          openCves: ['CVE-2026-333333'],
          alerts: [{ ghsa: 'GHSA-undici-000-xxxx', cve: 'CVE-2026-333333' }],
        },
      ],
    });

    const partial = section(body, 'Partial leftovers');
    assert.match(
      partial,
      /\| package \| before \| after \| remaining \| CVEs remaining \|/,
    );
    assert.match(
      partial,
      /\| minimatch \| 10\.2\.3, 11\.0\.8 \| 10\.2\.3, 11\.0\.10 \| 10\.2\.3 \| \[CVE-2026-111111\]\(https:\/\/github\.com\/advisories\/GHSA-aaaa-bbbb-cccc\) \|/,
    );
    assert.doesNotMatch(partial, /CVE-2026-222222/);
    assert.match(
      partial,
      /\| ip-address \| 9\.0\.5 \| 9\.0\.5, 10\.7\.7 \| 9\.0\.5 \| \[GHSA-only-0000-xxxx\]\(https:\/\/github\.com\/advisories\/GHSA-only-0000-xxxx\) \|/,
    );

    const unchanged = section(body, 'Unchanged');
    assert.match(unchanged, /\| package \| before \| after \| remaining \|/);
    assert.doesNotMatch(unchanged, /CVEs remaining/);
    assert.doesNotMatch(unchanged, /CVE-2026-333333/);
  });

  it('prints a dash when a partial row has no advisory id', () => {
    const body = formatBumpPrBody({
      workspace: 'orchestrator',
      results: [
        {
          package: 'lodash',
          status: 'partial',
          versionsBefore: ['4.17.21'],
          versionsAfter: ['4.17.21', '4.17.23'],
          remaining: ['4.17.21'],
          cvesRemaining: [],
          openCves: [],
          cvesFixed: [],
          alerts: [],
        },
      ],
    });
    const partial = section(body, 'Partial leftovers');
    assert.match(
      partial,
      /\| lodash \| 4\.17\.21 \| 4\.17\.21, 4\.17\.23 \| 4\.17\.21 \| - \|/,
    );
  });
});

describe('ancestorManifestSummaryNotes', () => {
  it('surfaces ancestor-driven package.json edits with parent names', () => {
    const notes = ancestorManifestSummaryNotes([
      {
        package: 'qs',
        ancestorAuto: true,
        ancestorManifestPathsChanged: [
          'plugins/dynamic-plugins-info-backend/package.json',
          'plugins/scalprum-backend/package.json',
        ],
        ancestorAttemptedParents: ['body-parser', 'express'],
      },
      {
        package: 'lodash',
        ancestorAuto: false,
        ancestorManifestPathsChanged: ['package.json'],
      },
    ]);
    assert.deepEqual(notes, [
      '- Ancestor bump for `qs` edited 2 package.jsons (parents: body-parser, express).',
    ]);
  });

  it('returns no notes when ancestor bumps left manifests alone', () => {
    assert.deepEqual(
      ancestorManifestSummaryNotes([
        {
          package: 'qs',
          ancestorAuto: true,
          ancestorManifestPathsChanged: [],
          ancestorAttemptedParents: ['express'],
        },
      ]),
      [],
    );
  });
});
