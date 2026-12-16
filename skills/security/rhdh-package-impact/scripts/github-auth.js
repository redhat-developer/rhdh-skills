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
 * Resolve a GitHub PAT for Dependabot REST calls.
 *
 * Source: process.env.GITHUB_TOKEN or process.env.GH_TOKEN, already set by
 * the caller. These scripts do not read credential files.
 *
 * Never uses: a token flag, the gh CLI, or git credential helpers.
 */

/**
 * @param {{ requiredFor?: string }} [opts]
 * @returns {string}
 */
export function resolveGithubToken(opts = {}) {
  const token = process.env.GITHUB_TOKEN || process.env.GH_TOKEN;
  if (!token) {
    const purpose = opts.requiredFor ? ` (${opts.requiredFor})` : '';
    throw new Error(
      `GitHub PAT required${purpose}. Set GITHUB_TOKEN or GH_TOKEN in the ` +
        'process environment before running. Do not pass a token on the ' +
        'command line, and do not use the gh CLI or git credential helpers. ' +
        'These scripts call api.github.com via REST.',
    );
  }
  return token;
}
