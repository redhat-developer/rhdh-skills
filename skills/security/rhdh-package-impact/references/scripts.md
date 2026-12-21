# Scripts


Skill scripts live in `scripts/` next to this file. Resolve `SKILL_DIR` to this skill directory (where `SKILL.md` lives).

### 1. Discover packages from Dependabot alerts (default input)

Pull open alerts for the workspace and compile the unique package list used for impact assessment:

```bash
GITHUB_TOKEN=… node "$SKILL_DIR/scripts/list-dependabot-packages.js" <workspace>
GITHUB_TOKEN=… node "$SKILL_DIR/scripts/list-dependabot-packages.js" <workspace> --json
node "$SKILL_DIR/scripts/list-dependabot-packages.js" <workspace> --alerts-json /path/to/dependabot-alerts.json
```

`<workspace>` may be `homepage`, `workspaces/homepage`, `rhdh` (core product lockfile), or `workspaces/homepage/yarn.lock`.

| Flag | Effect |
|------|--------|
| (default) | Plugins: all open alerts under `workspaces/<name>/`. RHDH core (`rhdh`): product `yarn.lock` + `packages/` + `plugins/` (not e2e/.ci). On **release-1.10 only**, package discovery also includes `dynamic-plugins/` alerts into that same list |
| `--exact-manifest` | Only the exact yarn.lock (or given file) path |
| `--base <branch>` | Release train for dual-lockfile discovery (else `CVE_BASE_BRANCH`, else infer from git HEAD) |
| `--json` | Packages + alert details |
| `--alerts-json <file>` | Use a runner snapshot; skip REST and token (required under Fullsend) |
| (default stdout) | One package name per line (pipe-friendly); summary on stderr |

When the user names a workspace but does **not** supply a package list, **always start here** — do not invent packages.

### 2. Classify impact — for each discovered package

```bash
# Single package (detailed)
node "$SKILL_DIR/scripts/classify-cve-source.js" <workspace> <package> --repo-root /path/to/plugins-repo

# Multiple packages → markdown classification table (default)
node "$SKILL_DIR/scripts/classify-cve-source.js" --repo-root /path/to/plugins-repo \
  <workspace> pkg1 pkg2 pkg3

# Explicit table for one package
node "$SKILL_DIR/scripts/classify-cve-source.js" --repo-root /path/to/plugins-repo \
  <workspace> <package> --table

# JSON
node "$SKILL_DIR/scripts/classify-cve-source.js" --repo-root /path/to/plugins-repo \
  <workspace> <package> --json
```

Batch from Dependabot package list:

```bash
REPO=/path/to/plugins-repo
WS=homepage
pkgs=$(GITHUB_TOKEN=… node "$SKILL_DIR/scripts/list-dependabot-packages.js" "$WS")
node "$SKILL_DIR/scripts/classify-cve-source.js" --repo-root "$REPO" "$WS" $pkgs
```

### 3. Check patch level vs Dependabot fix (prod patched, runner alerts remain?)

```bash
# Markdown classification/patch table (default)
GITHUB_TOKEN=… node "$SKILL_DIR/scripts/check-dependabot-patch-status.js" \
  --repo-root /path/to/plugins-repo <workspace>

GITHUB_TOKEN=… node "$SKILL_DIR/scripts/check-dependabot-patch-status.js" \
  --repo-root /path/to/plugins-repo <workspace> <package> --json

node "$SKILL_DIR/scripts/check-dependabot-patch-status.js" \
  --repo-root /path/to/plugins-repo --alerts-json /path/to/dependabot-alerts.json <workspace>
```

For each package with open alerts, reports:

- `classification` / `customerImpact` (via classify)
- `resolvedVersions` from workspace `yarn.lock`
- `firstPatchedVersions` / vulnerable ranges from Dependabot
- `fullyPatchedInLockfile`
- `openAlertCounts` by manifest class (`PLUGIN_PROD`, `RUNNER`, `LOCKFILE`, …)
- `verdict` and `safeToDismissRunnerAlerts`

Use this when the user asks whether alerts can be dismissed because the package is patched everywhere except runners.

### 4. List / dismiss Dependabot alerts — only after classify / patch-status

**Fullsend:** do not run this script. When `FULLSEND_OUTPUT_DIR` is set it
exits non-zero for any invocation (list or dismiss). Report dismiss candidates
in the run summary only.

Dry run:

```bash
GITHUB_TOKEN=… node "$SKILL_DIR/scripts/close-dependabot-alerts.js" <workspace> <package> --json
```

Dismiss (interactive — **omit `--yes`**):

```bash
# Package-level RUNNER_ONLY / PLUGIN_DEV_ONLY / WORKSPACE_DEV_ONLY
GITHUB_TOKEN=… node "$SKILL_DIR/scripts/close-dependabot-alerts.js" <workspace> <package> \
  --close --reason not_used \
  --comment "runner-only in <workspace>; classification=RUNNER"

GITHUB_TOKEN=… node "$SKILL_DIR/scripts/close-dependabot-alerts.js" <workspace> <package> \
  --close --reason not_used \
  --comment "plugin-dev-only in <workspace>; classification=PLUGIN_DEV; not a prod vuln — prefer bump for SBOM hygiene"

GITHUB_TOKEN=… node "$SKILL_DIR/scripts/close-dependabot-alerts.js" <workspace> <package> \
  --close --reason not_used \
  --comment "workspace-dev-only in <workspace>; classification=WORKSPACE_DEV; not a prod vuln — prefer bump for SBOM hygiene"

# Alert-level PATCHED_EXCEPT_RUNNER — exact runner manifests only
GITHUB_TOKEN=… node "$SKILL_DIR/scripts/close-dependabot-alerts.js" \
  workspaces/<workspace>/packages/backend/package.json <package> \
  --close --reason not_used \
  --comment "prod patched; runner alert only; classification=…"
```

Defaults to detected remote repo (`--repo`, then `GITHUB_REPOSITORY`, then `origin` remote). Local analysis comes from `--repo-root` / current checkout.

### 5. Prepare bump branch (`prepare-workspace-bump.js`)

Before bumping interactively, reset a clean branch from `upstream/main`.
Under Fullsend, skip the reset — the runner already cloned and set up the
branch. Use `--verify-only` (or rely on auto-detect when `FULLSEND_OUTPUT_DIR`
is set) to check the lockfile only.

```bash
node "$SKILL_DIR/scripts/prepare-workspace-bump.js" --repo-root /path/to/plugins-repo <workspace>
node "$SKILL_DIR/scripts/prepare-workspace-bump.js" --repo-root /path/to/plugins-repo <workspace> --verify-only
node "$SKILL_DIR/scripts/prepare-workspace-bump.js" --repo-root /path/to/plugins-repo <workspace> --dry-run
node "$SKILL_DIR/scripts/prepare-workspace-bump.js" --repo-root /path/to/plugins-repo <workspace> --json
```

| Flag | Default | Effect |
|------|---------|--------|
| `--repo-root <path>` | cwd walk-up / `RHDH_PLUGINS_ROOT` / `RHDH_CORE_ROOT` | Plugins monorepo or rhdh core checkout |
| `--upstream <remote>` | `upstream` | Remote that tracks `redhat-developer/rhdh-plugins` |
| `--base <branch>` | `main` | Branch to `git fetch` / reset onto. Use `release-X.Y` for release trains (prefer a worktree) |
| `--branch <name>` | `chore/<workspace>-cve-bumps` (or `…-release-X.Y` when `--base` is a release) | Local branch created with `checkout -B` |
| `--verify-only` | auto on Fullsend | Verify lockfile + report HEAD; no `git fetch` / `checkout` |
| `--reset-branch` | off | Force interactive reset even when `FULLSEND_OUTPUT_DIR` is set |
| `--dry-run` | off | Print plan only; no `git fetch` / `checkout` |
| `--json` | off | Machine-readable result on stdout |

Behavior:

1. Verifies `workspaces/<workspace>/yarn.lock` exists.
2. **Interactive (default):** `git fetch <upstream> <base>`, then
   `git checkout -B chore/<workspace>-cve-bumps <upstream>/<base>`.
3. **Fullsend / `--verify-only`:** report current branch/HEAD only. Do not
   fetch or checkout — that fights Fullsend’s clone/branch protocol.
4. Prints suggested next commands (`list-dependabot-packages.js`, then
   `bump-workspace-packages.js --json | format-bump-pr.js`).

Does **not** commit, push, open a PR, run `yarn`, or touch unrelated untracked
paths (e.g. other local workspace checkouts).

### 5a. Bump packages (`yarn up -R`)

Run `bump-workspace-packages.js` to `yarn up -R` one or more packages (or all
open-alert packages when none are named), then `yarn install`, and on plugins
monorepos `yarn dedupe` (Fullsend / `--immutable` hygiene). **RHDH core skips
dedupe by default** — CVE bumps must not silently collapse the root lockfile
(seen on release-1.10 when `@react-stately/*` sections disappeared). Pass
`--dedupe` only for intentional normalization. Print a markdown table of
version changes, classifications, open CVEs, and CVEs that look fixed.

**Known no-major-bump packages** (see `same-major-yarn-up.js`, currently
`http-proxy-middleware`): bare `yarn up -R` can jump majors on wide
descriptors like `*` (e.g. 3.0.3 → 4.2.0 even though the CVE is fixed on
3.0.6+ and v4 is ESM-only). After `yarn up -R` for those packages only, the
script re-pins jumped descriptors to the latest prior major via
`yarn set resolution`. Do not generalize — add a package to the list when a
concrete case appears.

**Never `yarn up` `@backstage/*` or `@backstage-community/*`.** The bump script
skips those (status `skipped`) even when they appear in Dependabot alerts or
are named on the command line.

**Manual only** (do not automate via this script): complex lockfile cases such as
`fast-xml-parser` (dual major lines, `yarn set resolution`, targeted `yarn up` on
specific AWS clients). Handle those by hand after classifying impact.

```bash
node "$SKILL_DIR/scripts/bump-workspace-packages.js" --repo-root /path/to/plugins-repo <workspace>
node "$SKILL_DIR/scripts/bump-workspace-packages.js" --repo-root /path/to/plugins-repo <workspace> <package>…
node "$SKILL_DIR/scripts/bump-workspace-packages.js" --repo-root /path/to/plugins-repo <workspace> --json
node "$SKILL_DIR/scripts/bump-workspace-packages.js" --repo-root /path/to/plugins-repo --alerts-json /path/to/dependabot-alerts.json <workspace> --json
node "$SKILL_DIR/scripts/bump-workspace-packages.js" --repo-root /path/to/plugins-repo <workspace> <package> --dry-run
```

| Flag | Default | Effect |
|------|---------|--------|
| `--repo-root <path>` | cwd walk-up / `RHDH_PLUGINS_ROOT` / `RHDH_CORE_ROOT` | Plugins monorepo or rhdh core checkout |
| `--repo <owner/name>` | auto-detect | GitHub repo for Dependabot CVE metadata |
| `--alerts-json <file>` | — | Use a runner snapshot; skip REST and token |
| `--base <branch>` | — | Recorded in JSON for `format-bump-pr` titles (`release-X.Y` → `[release-X.Y] fix(deps): …`) |
| `--dry-run` | off | Report only; no `yarn up` / `install` / `dedupe` |
| `--dedupe` | off | Force `yarn dedupe` after install (overrides rhdh-core default skip) |
| `--no-dedupe` | off | Skip `yarn dedupe` after install (overrides plugins default) |
| `--no-ancestors` | off | Skip allowlisted leftover ancestor bumps (`qs`) |
| `--json` | off | Machine-readable result on stdout |

Behavior:

1. Resolves package list from argv or open Dependabot alerts under the workspace
   (plugins: `workspaces/<name>/`; rhdh product). On **rhdh-core release-1.10
   only**, the product / main Dependabot package set is assumed to also apply
   to wrapped plugins under `dynamic-plugins/` (intentional gap-closer; not
   always exact) — see `release-1.10-dual-lockfile.js` (**REMOVE WHEN EOL**).
   `main` / `release-2.1+` stay root-only.
2. Records lockfile versions **before** each bump.
3. Skips `@backstage/*` and `@backstage-community/*`. For each remaining package,
   runs bare `yarn up -R <package>` (Yarn forbids ranges with `-R`). For **known
   no-major-bump packages** (currently `http-proxy-middleware`), if a descriptor
   major-jumped (e.g. `*` 3 → 4), re-pins it to the latest prior major via
   `yarn set resolution`. Then `yarn install` (retried once on failure). On
   **plugins monorepos**, `yarn dedupe` follows (unless `--no-dedupe`) so CI
   `--immutable` matches Fullsend hygiene. On **rhdh-core**, skip dedupe
   unless `--dedupe` — the committed root lockfile is the contract; silent
   dedupe has broken older release branches.
4. If an **allowlisted leftover** (see `ancestor-allowlist.js`) still has a
   CVE-vulnerable resolved version after `yarn up -R` — a second lockfile line
   **or** a single parent-held unpatched pin — runs `bump-package-ancestors.js`
   for that package automatically (**even when step 3 `yarn install` failed** —
   parent bumps snapshot/revert yarn.lock and package.json). A single
   **patched** line is done; do not walk parents. Pass `--no-ancestors` to
   skip. Other leftover packages are **not** a cue to walk parents — those
   ancestor bumps stay opt-in (see 5c).
5. **react-router pair sync:** if the bump set includes `react-router` or
   `react-router-dom` and the other is in the lockfile, both are bumped. After
   the steps above, if same-major highs still disagree, `react-router-dom` is
   aligned to `react-router` via lockfile-only `yarn set resolution` (avoids
   Qodo / review findings from version skew).
6. Classifies each package and compares before/after versions against open advisory ranges.
7. Prints a table: `package`, `classification`, `status`, `versions_before`, `versions_after`, `first_patched`, `open_cves`, `cves_fixed`.
8. **release-1.10 only:** for packages still vulnerable in
   `dynamic-plugins/yarn.lock`, also `yarn up -R` + `yarn install` there (no
   dedupe) and emit `dualLockfile` on JSON. Gate is `--base` / git branch
   containing `release-1.10`.

`status` values: `fixed` (all vulnerable resolved versions cleared), `partial`, `unchanged`, `updated`, `skipped` (`@backstage/*` / `@backstage-community/*` denylist), `dry-run`, `error` (lockfile still vulnerable after the full bump pipeline — a non-zero `yarn up -R` exit alone does not set `error` when install/dedupe/ancestors already fixed the lockfile).

`--json` also includes `remaining` (after versions still in an open advisory range), `cvesRemaining` (advisory ids that still match a resolved version), compact `alerts` (`ghsa`, `cve`, `vulnerableRange`, `firstPatched`) per package, hygiene fields `installError`, `installRetried`, `dedupeError`, `ancestorsDespiteInstallFailure`, optional `base`, and on release-1.10 `dualLockfile`. Use that JSON for PR body tables — do not paste the bump script’s combined `status` table into the PR.

### 5b. PR body tables (`format-bump-pr.js`)

After a bump, pipe `--json` into `format-bump-pr.js` for the PR description. It prints **Fully fixed** (`package | before | after | CVEs cleared`), **Partial leftovers** (`package | before | after | remaining | CVEs remaining`), and **Unchanged** (`package | before | after | remaining`; `yarn up -R` did not move resolved versions). Fully fixed **CVEs cleared** and Partial leftovers **CVEs remaining** are one markdown link per finding: **CVE** when Dependabot has a CVE id, **GHSA** otherwise. **CVEs remaining** lists advisories that still match a resolved version after the bump. Skipped `@backstage/*` / `@backstage-community/*` rows are omitted. Do not add a skipped-packages section or a Test plan.

```bash
node "$SKILL_DIR/scripts/bump-workspace-packages.js" --repo-root /path/to/plugins-repo <workspace> --json \
  | node "$SKILL_DIR/scripts/format-bump-pr.js"
node "$SKILL_DIR/scripts/bump-workspace-packages.js" --repo-root /path/to/plugins-repo \
  --alerts-json /path/to/dependabot-alerts.json <workspace> --json \
  | node "$SKILL_DIR/scripts/format-bump-pr.js"
node "$SKILL_DIR/scripts/format-bump-pr.js" --with-title bump.json
node "$SKILL_DIR/scripts/format-bump-pr.js" --title bump.json
```

| Flag | Default | Effect |
|------|---------|--------|
| `--title` | off | Print only the PR title |
| `--with-title` | off | Print that title, then the PR body |
| `--base <branch>` | bump JSON `base` | `release-X.Y` → `[release-X.Y] fix(deps): …`; main stays unprefixed |

`partial` rows go in Partial leftovers. `unchanged` rows (including `status: error`
when the lockfile did not move) go in Unchanged. The `remaining` cell always
describes the CVE leftover — never raw `yarn up` stderr. Use `yarnError` on
bump `--json` or the bump script stderr summary for command failures.

- `needs <first_patched>` when before === after and every resolved version is still vulnerable
- `still N.x; patched line is <first_patched>` when leftover is one major and the only patched line is a different major (e.g. react-router 6.x vs 7.18.0)
- leftover resolved versions otherwise (e.g. `6.14.2`, `4.17.21`)

The Partial leftovers **CVEs remaining** cell uses the same advisory links. A row with no advisory id prints `-`. Cleared advisories stay in Fully fixed.

Show the formatted body to the user before `gh pr create` unless they already asked to open a PR.

### 5c. Ancestor-chain bumps

**Allowlisted leftovers** (see `scripts/ancestor-allowlist.js`) are
ancestor-bumped automatically by `bump-workspace-packages.js` when `yarn up -R`
leaves a leftover held by a parent: still-vulnerable extra resolved lines, or a
single unpatched pin. A single patched line is not a leftover. Success is
**CVE leftover gone** (Dependabot ranges), not a single remaining lockfile
line — more than one patched version is OK. `qs` leftovers are a
`qs@npm:~6.15.x` line (e.g. 6.15.5) held by `express` / `body-parser` when the
open advisory needs ≥ 6.16.1; bumping those parents (`express` ≥ 4.22.3 /
`body-parser` ≥ 1.20.8) clears it. Only packages that **declare** the leftover
are bumped — yarn-why consumers (e.g. `supertest` above `qs`) are not.
`js-cookie` leftovers are a single `2.2.1` pin held by `react-use`; a parent
bump moves it to a patched 3.x.

**Do not run `bump-package-ancestors.js` for any other package unless the user
explicitly asks.** Leftover versions after `yarn up -R` are reported as
partial/unchanged; they are not a cue to walk parents.

When the user asks (or the allowlist runs), `bump-package-ancestors.js`
selects lockfile dependents of the leftover and reverts yarn.lock **and**
package.json collateral when parent bumps do not clear the CVE leftover.
Parent bumps that major-jump the parent itself are skipped. Successful
ancestor bumps also run `yarn install`, then `yarn dedupe` on plugins
monorepos only (same layout default as the bump script; `--dedupe` /
`--no-dedupe` override). JSON includes `manifestPathsChanged` when parent
bumps edit workspace manifests.

```bash
node "$SKILL_DIR/scripts/bump-package-ancestors.js" --repo-root /path/to/plugins-repo <workspace> <package>
node "$SKILL_DIR/scripts/bump-package-ancestors.js" --repo-root /path/to/plugins-repo <workspace> <package> --fast --json
```

| Flag | Default | Effect |
|------|---------|--------|
| `--max-parents <n>` | `8` | Max parents to try per depth tier |
| `--max-depth <n>` | `2` | Ancestor depth from target |
| `--fast` | off | `--max-depth 1`, `--max-parents 4`; fail fast on no progress |
| `--dry-run` | off | Plan only; no `yarn up` |

After bumping, re-run `check-dependabot-patch-status.js` to confirm patch level and whether dismiss is appropriate.
