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

import assert from 'node:assert/strict';
import { mkdtemp, mkdir, readFile, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { describe, it } from 'node:test';

import {
  changedManifestPaths,
  findLockfileParents,
  findParentsByDepth,
  getCandidatesForDepth,
  introducedNewMajor,
  listPackageJsonPaths,
  restoreParentCollateral,
  snapshotLockfile,
  snapshotManifests,
} from './bump-package-ancestors.js';

/**
 * Lockfile + yarn why shaped like rhdh-core after yarn up -R qs leaves a
 * ~6.15.x line (GHSA-6pq8-jhm2-2vcw needs ≥ 6.16.1), with the Parasol
 * collateral chain supertest → superagent → qs still present.
 */
const QS_LOCKFILE = `"body-parser@npm:1.20.3":
  version: 1.20.3
  dependencies:
    qs: "npm:6.13.0"

"express@npm:4.22.2":
  version: 4.22.2
  dependencies:
    body-parser: "npm:1.20.3"
    qs: "npm:~6.15.1"

"qs@npm:6.15.5, qs@npm:~6.15.1":
  version: 6.15.5

"qs@npm:^6.14.0":
  version: 6.16.1

"superagent@npm:^8.1.2":
  version: 8.1.2
  dependencies:
    qs: "npm:^6.14.0"

"supertest@npm:6.3.4":
  version: 6.3.4
  dependencies:
    superagent: "npm:^8.1.2"
`;

const QS_WHY = `├─ @red-hat-developer-hub/dynamic-plugins-info-backend@workspace:plugins/dynamic-plugins-info-backend
│  └─ express@npm:4.22.2
│     └─ qs@npm:6.15.5 [1a2b]
├─ @red-hat-developer-hub/licensed-users-info-backend@workspace:plugins/licensed-users-info-backend
│  └─ body-parser@npm:1.20.3
│     └─ qs@npm:6.15.5 [1a2b]
└─ @red-hat-developer-hub/scalprum-backend@workspace:plugins/scalprum-backend
   └─ supertest@npm:6.3.4
      └─ superagent@npm:8.1.2
         └─ qs@npm:6.16.1 [3c4d]
`;

const QS_ALERTS = [
  {
    vulnerableRange: '<6.16.1',
    firstPatched: '6.16.1',
    ghsa: 'GHSA-6pq8-jhm2-2vcw',
    cve: null,
  },
];

const PLUGIN_MANIFEST = `{
  "name": "@red-hat-developer-hub/dynamic-plugins-info-backend",
  "dependencies": {
    "express": "4.22.2"
  },
  "devDependencies": {
    "supertest": "6.3.4",
    "@types/supertest": "6.0.3"
  }
}
`;

function makeSemver() {
  const coerce = v => {
    const m = String(v).match(/(\d+)\.(\d+)\.(\d+)/);
    return m
      ? {
          version: m[1] + '.' + m[2] + '.' + m[3],
          major: Number(m[1]),
          minor: Number(m[2]),
          patch: Number(m[3]),
        }
      : null;
  };
  const parts = v => {
    const c = coerce(v);
    return c ? [c.major, c.minor, c.patch] : null;
  };
  const cmp = (a, b) => {
    const pa = parts(a);
    const pb = parts(b);
    if (!pa || !pb) return 0;
    for (let i = 0; i < 3; i += 1) {
      if (pa[i] !== pb[i]) return pa[i] - pb[i];
    }
    return 0;
  };
  return {
    coerce,
    major: v => (typeof v === 'object' ? v.major : parts(v)?.[0]),
    gte: (a, b) => cmp(a, b) >= 0,
    satisfies(version, range) {
      const coerced = coerce(version);
      if (!coerced) return false;
      const r = String(range || '').trim();
      // Yarn lock dep specs we care about in these fixtures.
      if (r === '~6.15.1') {
        return (
          coerced.major === 6 &&
          coerced.minor === 15 &&
          coerced.patch >= 1 &&
          coerced.patch <= 9
        );
      }
      if (r === '6.13.0') {
        return coerced.version === '6.13.0';
      }
      if (r === '^6.14.0') {
        return (
          coerced.major === 6 &&
          (coerced.minor > 14 ||
            (coerced.minor === 14 && coerced.patch >= 0))
        );
      }
      const m = r.match(/^(<=|>=|<|>)(\d+\.\d+\.\d+)$/);
      if (!m) return false;
      const delta = cmp(coerced.version, m[2]);
      if (m[1] === '<') return delta < 0;
      if (m[1] === '<=') return delta <= 0;
      if (m[1] === '>') return delta > 0;
      return delta >= 0;
    },
  };
}

const semver = makeSemver();

describe('findLockfileParents', () => {
  it('returns packages that declare qs, not consumers like supertest', () => {
    assert.deepEqual(findLockfileParents(QS_LOCKFILE, 'qs'), [
      'body-parser',
      'express',
      'superagent',
    ]);
  });
});

describe('findParentsByDepth', () => {
  it('includes yarn-why consumers above qs (the old buggy candidate set)', () => {
    const byDepth = findParentsByDepth(QS_WHY, 'qs');
    assert.deepEqual([...byDepth.get(1)].sort(), [
      'body-parser',
      'express',
      'superagent',
    ]);
    // supertest is above superagent→qs; old selection would bump it at depth 2.
    assert.deepEqual([...byDepth.get(2)].sort(), ['supertest']);
  });
});

describe('getCandidatesForDepth (rhdh-core qs leftover)', () => {
  it('dry-run candidates are lockfile dependents only — never supertest', () => {
    const depth1 = getCandidatesForDepth({
      whyOutput: QS_WHY,
      lockfileText: QS_LOCKFILE,
      packageName: 'qs',
      depth: 1,
      maxParents: 8,
      visitedParents: new Set(),
      semver,
      alerts: QS_ALERTS,
      versionsCurrent: ['6.15.5', '6.16.1'],
    });
    assert.deepEqual([...depth1].sort(), [
      'body-parser',
      'express',
      'superagent',
    ]);
    assert.ok(!depth1.includes('supertest'));

    const depth2 = getCandidatesForDepth({
      whyOutput: QS_WHY,
      lockfileText: QS_LOCKFILE,
      packageName: 'qs',
      depth: 2,
      maxParents: 8,
      visitedParents: new Set(),
      semver,
      alerts: QS_ALERTS,
      versionsCurrent: ['6.15.5', '6.16.1'],
    });
    assert.deepEqual(depth2, []);
  });

  it('ranks parents that hold the leftover qs range ahead of patched-only parents', () => {
    const ranked = getCandidatesForDepth({
      whyOutput: QS_WHY,
      lockfileText: QS_LOCKFILE,
      packageName: 'qs',
      depth: 1,
      maxParents: 8,
      visitedParents: new Set(),
      semver,
      alerts: QS_ALERTS,
      versionsCurrent: ['6.15.5', '6.16.1'],
    });
    // express holds ~6.15.1 (matches 6.15.5 leftover); superagent holds ^6.14.0
    // (also satisfies 6.15.5); body-parser holds exact 6.13.0 (no leftover hold).
    assert.equal(ranked[ranked.length - 1], 'body-parser');
    assert.ok(ranked.indexOf('express') < ranked.indexOf('body-parser'));
  });

  it('falls back to yarn-why depth when lockfile text is missing', () => {
    const depth2 = getCandidatesForDepth({
      whyOutput: QS_WHY,
      lockfileText: '',
      packageName: 'qs',
      depth: 2,
      maxParents: 8,
      visitedParents: new Set(),
      semver,
      alerts: QS_ALERTS,
      versionsCurrent: ['6.15.5'],
    });
    assert.ok(depth2.includes('supertest'));
  });
});

describe('introducedNewMajor', () => {
  it('flags the Parasol-style supertest 6 → 7 jump and ignores express patch', () => {
    assert.equal(introducedNewMajor(semver, ['6.3.4'], ['7.3.2']), true);
    assert.equal(introducedNewMajor(semver, ['4.22.2'], ['4.22.3']), false);
    assert.equal(introducedNewMajor(semver, [], ['7.3.2']), false);
  });
});

describe('parent collateral snapshot / restore', () => {
  it('lists package.json under plugins/ and skips node_modules', async () => {
    const root = await mkdtemp(join(tmpdir(), 'ancestor-manifests-'));
    const pluginDir = join(root, 'plugins', 'dynamic-plugins-info-backend');
    const nestedNm = join(pluginDir, 'node_modules', 'supertest');
    await mkdir(pluginDir, { recursive: true });
    await mkdir(nestedNm, { recursive: true });
    await writeFile(join(root, 'package.json'), '{"name":"rhdh"}\n');
    await writeFile(join(pluginDir, 'package.json'), PLUGIN_MANIFEST);
    await writeFile(join(nestedNm, 'package.json'), '{"name":"supertest"}\n');

    const paths = await listPackageJsonPaths(root);
    assert.equal(paths.length, 2);
    assert.ok(paths.some(p => p.endsWith(join('plugins', 'dynamic-plugins-info-backend', 'package.json'))));
    assert.ok(!paths.some(p => p.includes('node_modules')));
  });

  it('restores yarn.lock and plugin package.json after a failed or incomplete parent attempt', async () => {
    const root = await mkdtemp(join(tmpdir(), 'ancestor-revert-'));
    const pluginDir = join(
      root,
      'plugins',
      'dynamic-plugins-info-backend',
    );
    await mkdir(pluginDir, { recursive: true });
    const lockPath = join(root, 'yarn.lock');
    const manifestPath = join(pluginDir, 'package.json');

    await writeFile(lockPath, QS_LOCKFILE);
    await writeFile(manifestPath, PLUGIN_MANIFEST);

    const lockBefore = await snapshotLockfile(lockPath);
    const packageJsonPaths = await listPackageJsonPaths(root);
    const manifestsBefore = await snapshotManifests(packageJsonPaths);

    // Simulate the Parasol bug: yarn up -R supertest rewrote the pin, and a
    // parent pass also churned the lockfile — then ancestorComplete: false.
    const collateralManifest = PLUGIN_MANIFEST.replace(
      '"supertest": "6.3.4"',
      '"supertest": "^7.3.2"',
    );
    const collateralLock = QS_LOCKFILE.replace(
      '"supertest@npm:6.3.4":\n  version: 6.3.4',
      '"supertest@npm:^7.3.2":\n  version: 7.3.2',
    );
    await writeFile(manifestPath, collateralManifest);
    await writeFile(lockPath, collateralLock);

    const manifestsAfter = await snapshotManifests(packageJsonPaths);
    assert.deepEqual(changedManifestPaths(manifestsBefore, manifestsAfter), [
      manifestPath,
    ]);

    await restoreParentCollateral({
      lockPath,
      lockfileContent: lockBefore,
      manifestSnapshot: manifestsBefore,
    });

    assert.equal(await readFile(lockPath, 'utf8'), QS_LOCKFILE);
    assert.equal(await readFile(manifestPath, 'utf8'), PLUGIN_MANIFEST);
    assert.match(await readFile(manifestPath, 'utf8'), /"supertest": "6\.3\.4"/);
    assert.doesNotMatch(
      await readFile(manifestPath, 'utf8'),
      /"supertest": "\^7\.3\.2"/,
    );
  });

  it('keeps intentional express pin bumps when restore is not called', async () => {
    const root = await mkdtemp(join(tmpdir(), 'ancestor-keep-'));
    const pluginDir = join(root, 'plugins', 'scalprum-backend');
    await mkdir(pluginDir, { recursive: true });
    const manifestPath = join(pluginDir, 'package.json');
    await writeFile(manifestPath, PLUGIN_MANIFEST);

    const paths = await listPackageJsonPaths(root);
    const before = await snapshotManifests(paths);
    const intentional = PLUGIN_MANIFEST.replace(
      '"express": "4.22.2"',
      '"express": "4.22.3"',
    );
    await writeFile(manifestPath, intentional);
    const after = await snapshotManifests(paths);

    assert.deepEqual(changedManifestPaths(before, after), [manifestPath]);
    assert.match(await readFile(manifestPath, 'utf8'), /"express": "4\.22\.3"/);
    // No restore — complete ancestor bump keeps the parent manifest edit.
  });
});
