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

/**
 * Shared Yarn Berry invocation for package-impact scripts.
 *
 * Prefer workspace `.yarnrc.yml` yarnPath (catalog / plugins monorepo), then
 * repo-root yarnPath (rhdh-core). Falling back to PATH `yarn` breaks catalog
 * midstream when Corepack / classic Yarn outside the workspace rewrites the
 * Berry lockfile (seen as `# yarn lockfile v1`).
 *
 * SkillSpector: keep execFile commands as ordinary string literals
 * (`process.execPath` or `yarn`) with a concrete argv array — do not pass a
 * runtime-chosen command variable into execFile.
 */

import { execFile as execFileCb } from 'child_process';
import { existsSync } from 'fs';
import { readFile } from 'fs/promises';
import { resolve as resolvePath } from 'path';
import { promisify } from 'util';

const execFile = promisify(execFileCb);

/**
 * @param {...string} roots Directories to search for `.yarnrc.yml` yarnPath,
 *   in preference order (workspace first, then repo root).
 * @returns {Promise<string|null>} Absolute path to the Yarn Berry script, or
 *   null to use PATH `yarn`.
 */
export async function resolveYarnScript(...roots) {
  for (const root of roots) {
    if (!root) continue;
    const yarnrcPath = resolvePath(root, '.yarnrc.yml');
    if (!existsSync(yarnrcPath)) continue;
    const yarnrc = await readFile(yarnrcPath, 'utf8');
    const match = yarnrc.match(/^yarnPath:\s*(.+)$/m);
    if (!match) continue;
    const yarnPath = match[1].trim().replace(/^["']|["']$/g, '');
    const yarnScript = resolvePath(root, yarnPath);
    if (!existsSync(yarnScript)) continue;
    return yarnScript;
  }
  return null;
}

/**
 * Compatibility wrapper used by tests and callers that need the argv prefix.
 * @param {...string} roots
 * @returns {Promise<{ command: string, argsPrefix: string[] }>}
 */
export async function resolveYarnInvocation(...roots) {
  const yarnScript = await resolveYarnScript(...roots);
  if (yarnScript) {
    return { command: process.execPath, argsPrefix: [yarnScript] };
  }
  return { command: 'yarn', argsPrefix: [] };
}

/**
 * Run a yarn command with `--cwd` set to the workspace (or other target dir).
 * Resolves yarnPath from `cwd` first, then `repoRoot`.
 *
 * @param {string} repoRoot Checkout root (also process cwd for the child)
 * @param {string} cwd Workspace / yarn project directory
 * @param {string[]} args Yarn CLI args after the binary
 */
export async function runYarn(repoRoot, cwd, args) {
  const yarnScript = await resolveYarnScript(cwd, repoRoot);
  const yarnArgs = ['--cwd', cwd].concat(args);
  if (yarnScript) {
    const { stdout, stderr } = await execFile(
      process.execPath,
      [yarnScript].concat(yarnArgs),
      { cwd: repoRoot, maxBuffer: 20 * 1024 * 1024 },
    );
    return { stdout, stderr };
  }
  const { stdout, stderr } = await execFile('yarn', yarnArgs, {
    cwd: repoRoot,
    maxBuffer: 20 * 1024 * 1024,
  });
  return { stdout, stderr };
}

/**
 * @param {Error & { stderr?: Buffer | string }} error
 * @returns {string}
 */
export function yarnFailureMessage(error) {
  return error.stderr?.toString().trim() || error.message;
}

/**
 * @param {string} repoRoot
 * @param {string} workspaceDir
 * @param {string} packageName
 * @returns {Promise<string>}
 */
export async function runYarnWhy(repoRoot, workspaceDir, packageName) {
  try {
    const { stdout } = await runYarn(repoRoot, workspaceDir, [
      'why',
      '-R',
      packageName,
    ]);
    if (!stdout.trim()) {
      throw new Error(
        "yarn why returned no output; run 'yarn install' in the workspace first",
      );
    }
    return stdout;
  } catch (error) {
    throw new Error(
      'yarn why -R ' + packageName + ' failed: ' + yarnFailureMessage(error),
    );
  }
}
