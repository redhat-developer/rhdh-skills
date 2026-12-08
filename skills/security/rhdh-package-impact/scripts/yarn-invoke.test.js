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
import { mkdtemp, mkdir, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { describe, it } from 'node:test';

import { resolveYarnInvocation, yarnFailureMessage } from './yarn-invoke.js';

describe('resolveYarnInvocation', () => {
  it('prefers workspace yarnPath over repo-root yarnPath', async () => {
    const root = await mkdtemp(join(tmpdir(), 'yarn-invoke-'));
    const workspace = join(root, 'workspaces', 'catalog');
    await mkdir(join(workspace, '.yarn', 'releases'), { recursive: true });
    await mkdir(join(root, '.yarn', 'releases'), { recursive: true });
    const workspaceYarn = join(workspace, '.yarn', 'releases', 'yarn-ws.cjs');
    const rootYarn = join(root, '.yarn', 'releases', 'yarn-root.cjs');
    await writeFile(workspaceYarn, '// workspace yarn\n');
    await writeFile(rootYarn, '// root yarn\n');
    await writeFile(
      join(workspace, '.yarnrc.yml'),
      'yarnPath: .yarn/releases/yarn-ws.cjs\n',
    );
    await writeFile(
      join(root, '.yarnrc.yml'),
      'yarnPath: .yarn/releases/yarn-root.cjs\n',
    );

    const inv = await resolveYarnInvocation(workspace, root);
    assert.equal(inv.command, process.execPath);
    assert.deepEqual(inv.argsPrefix, [workspaceYarn]);
  });

  it('falls back to repo-root yarnPath when workspace has none', async () => {
    const root = await mkdtemp(join(tmpdir(), 'yarn-invoke-'));
    const workspace = join(root, 'workspaces', 'catalog');
    await mkdir(workspace, { recursive: true });
    await mkdir(join(root, '.yarn', 'releases'), { recursive: true });
    const rootYarn = join(root, '.yarn', 'releases', 'yarn-root.cjs');
    await writeFile(rootYarn, '// root yarn\n');
    await writeFile(
      join(root, '.yarnrc.yml'),
      'yarnPath: .yarn/releases/yarn-root.cjs\n',
    );

    const inv = await resolveYarnInvocation(workspace, root);
    assert.equal(inv.command, process.execPath);
    assert.deepEqual(inv.argsPrefix, [rootYarn]);
  });

  it('falls back to PATH yarn when no yarnPath exists', async () => {
    const root = await mkdtemp(join(tmpdir(), 'yarn-invoke-'));
    const inv = await resolveYarnInvocation(root);
    assert.deepEqual(inv, { command: 'yarn', argsPrefix: [] });
  });
});

describe('yarnFailureMessage', () => {
  it('prefers stderr over message', () => {
    assert.equal(
      yarnFailureMessage({ message: 'msg', stderr: Buffer.from('  err  ') }),
      'err',
    );
    assert.equal(yarnFailureMessage({ message: 'only' }), 'only');
  });
});
