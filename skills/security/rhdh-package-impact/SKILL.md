---
name: rhdh-package-impact
description: >-
  Classifies whether an npm package in a Backstage-style plugins monorepo
  (rhdh-plugins / community-plugins, workspaces/<name>/), the RHDH core repo
  (redhat-developer/rhdh, root yarn.lock), or a GitLab rhdh-plugin-catalog
  release workspace reaches shipped code (PLUGIN_PROD / CORE_PROD), plugin or
  core dev harnesses, local runners (plugins monorepo only), or workspace root
  (WORKSPACE_DEV). Discovers packages from open Dependabot alerts, classifies
  impact, checks first_patched_version, and bumps via yarn up -R. Use when
  assessing Dependabot alerts, CVE bumps on rhdh-plugins, community-plugins,
  or rhdh core, deciding if a CVE is runner-only vs shipped, interactively
  closing Dependabot alerts, or doing a downstream catalog Dependabot CVE
  lockfile bump on release-X.Y (skip-sync workspaces, reexport-dist-dynamic)
  when alerts come from an upstream GitHub Dependabot host — not for Version
  Packages / overlay promote into catalog.
metadata:
  author: Red Hat Developer Hub
  tags:
    - security
    - dependabot
    - cve
    - yarn
allowed-tools: Bash(node:*) Bash(yarn:*) Bash(git:*) Bash(gh:*)
permissions:
  - network
  - env
---

# plugins package impact

## Purpose

Classify whether an npm package from open Dependabot alerts reaches shipped
RHDH code (`PLUGIN_PROD` / `CORE_PROD`) or only local runners / plugin / workspace
dev harnesses, then bump the right lockfile or dismiss only when policy allows.

## Instructions

1. Resolve `SKILL_DIR` to this skill directory (where `SKILL.md` lives).
2. Pick a row from **Route** and load that workflow file.
3. Run the matching script from the **Scripts** table with
   `node "$SKILL_DIR/scripts/<script>" …`. Prefer `--alerts-json` under Fullsend;
   otherwise set `GITHUB_TOKEN` or `GH_TOKEN` in the process environment (never
   `--token`, never commit credentials).
4. Present classification / patch-status as a markdown table before any write.
5. External writes (dismiss, push, PR) go through `/mutation-gate`.

## Examples

```bash
# Discover open Dependabot packages for a workspace
GITHUB_TOKEN=… node "$SKILL_DIR/scripts/list-dependabot-packages.js" homepage --json

# Classify + patch-status table
GITHUB_TOKEN=… node "$SKILL_DIR/scripts/check-dependabot-patch-status.js" \
  --repo-root /path/to/rhdh-plugins homepage

# Bump lockfile packages, then format a PR body
node "$SKILL_DIR/scripts/bump-workspace-packages.js" --repo-root /path/to/rhdh-plugins \
  homepage --json | node "$SKILL_DIR/scripts/format-bump-pr.js" --with-title
```

## Goal

For a plugins monorepo workspace (`rhdh-plugins` / `community-plugins`), the
RHDH core repo (`redhat-developer/rhdh`), or a catalog midstream workspace on
`release-X.Y`:

1. Discover packages from open Dependabot alerts.
2. Classify each package (plugin/core prod, plugin/core/workspace dev, runner).
3. Check patch status vs `first_patched_version`.
4. Dismiss only when policy allows (exact runner/dev labels, or runner-only
   alert-level after prod is patched).
5. Bump lockfiles when needed; on catalog midstream, re-export `dist-dynamic/`
   after the workspace lock changes.

Dismissal targets exact `RUNNER`, `PLUGIN_DEV`, `CORE_DEV`, or `WORKSPACE_DEV`
only — never `PLUGIN_PROD` or `CORE_PROD`. On rhdh core, `packages/app` and
`packages/backend` ship as `CORE_PROD`.

## Route

| Intent | Load |
| --- | --- |
| Assess / classify / patch-status | [references/workflows/assess.md](references/workflows/assess.md) |
| Bump upstream plugins or rhdh core | [references/workflows/bump-workspace.md](references/workflows/bump-workspace.md) |
| Downstream catalog Dependabot CVE bump | [references/workflows/bump-catalog-midstream.md](references/workflows/bump-catalog-midstream.md) |
| Dismiss Dependabot alerts (policy) | [references/workflows/dismiss-alerts.md](references/workflows/dismiss-alerts.md) |
| RHDH core layout / CORE_PROD | [references/rhdh-core.md](references/rhdh-core.md) |
| Repo layouts | [references/repo-layouts.md](references/repo-layouts.md) |
| Dismissal policy detail | [references/dismissal-policy.md](references/dismissal-policy.md) |
| Classification labels | [references/classifications.md](references/classifications.md) |
| Script command reference | [references/scripts.md](references/scripts.md) |
| Agent checklist / report shape | [references/agent-workflow.md](references/agent-workflow.md) |

Not this skill: Version Packages → overlays → surgical catalog promote →
`/rhdh-plugin-midstream-propagate`.

## Classifications

| Label | Meaning | Customer impact |
|-------|---------|-----------------|
| `PLUGIN_PROD` | Published plugin `dependencies` / `peerDependencies` | high — fix; never dismiss |
| `CORE_PROD` | RHDH core shipped packages | high — never dismiss |
| `PLUGIN_DEV` | Plugin harness / tests | local-dev — dismissable when exact; prefer bump for SBOM |
| `CORE_DEV` | Core package `devDependencies` only | local-dev — dismissable when exact; prefer bump |
| `RUNNER` | Plugins monorepo `packages/app\|app-legacy\|backend` | local-dev — dismissable when exact; not used on rhdh core |
| `WORKSPACE_DEV` | Workspace root `devDependencies` | local-dev — dismissable when exact; prefer bump |
| `UNKNOWN` | Could not map | inspect `yarn why` |

Combined labels join with `+` (e.g. `PLUGIN_PROD+RUNNER`). Full policy and
patch-status verdicts: [references/dismissal-policy.md](references/dismissal-policy.md).

## Scripts

| Script | Role |
| --- | --- |
| `list-dependabot-packages.js` | Discover packages from open Dependabot alerts |
| `classify-cve-source.js` | Classify impact via `yarn why -R` |
| `check-dependabot-patch-status.js` | Classification + patch / dismiss verdicts |
| `close-dependabot-alerts.js` | List or dismiss alerts (interactive; never under Fullsend) |
| `prepare-workspace-bump.js` | Fetch upstream and create the bump branch |
| `bump-workspace-packages.js` | `yarn up -R`, install, optional dedupe, CVE summary |
| `format-bump-pr.js` | PR title/body from bump `--json` |
| `bump-package-ancestors.js` | Allowlisted leftover ancestor bumps (user-asked) |
| `github-auth.js` | Resolve `GITHUB_TOKEN` / `GH_TOKEN` from the environment |

Command flags, examples, and auth rules:
[references/scripts.md](references/scripts.md).

## Prerequisites

- Checkout is a plugins monorepo (`workspaces/NAME/yarn.lock`), rhdh core (root
  `yarn.lock` + `packages/`), or catalog midstream with the same workspace shape
- Prefer `yarn install` in the target workspace before classifying
- `node` ≥ 18
- `GITHUB_TOKEN` or `GH_TOKEN` in the process environment, or `--alerts-json`

## Limitations

- Does not bump `@backstage/*` or `@backstage-community/*`
- Does not run Dependabot dismiss under Fullsend (`FULLSEND_OUTPUT_DIR`)
- Complex dual-major bumps (for example `fast-xml-parser`) stay manual
- Category path `skills/security/` is intentional for this pack; some
  SkillEvaluator schema checks expect `skills/<name>/`

## Troubleshooting

| Error | Cause | Solution |
| --- | --- | --- |
| `GitHub PAT required` | Token missing from the process environment | Export `GITHUB_TOKEN` or `GH_TOKEN`, or pass `--alerts-json` |
| SkillEvaluator analysis-evasion / partial scan | Template literals next to `child_process` spawns | Keep spawn argv as ordinary strings (already done in scripts) |
| `close-dependabot-alerts.js` exits under Fullsend | `FULLSEND_OUTPUT_DIR` is set | Report dismiss candidates only; do not call the script |

## Completion

Assessment is complete when every package from open Dependabot alerts (or the
caller-supplied list) has a classification and patch-status verdict in a
markdown table, and dismiss candidates are named without dismissing unless the
user asked. A bump is complete when per-package before/after versions and
remaining CVE ranges are reported, any `format-bump-pr.js` body was previewed
before open, and lockfile edits stay local until a gated push or PR. On
rhdh-core, say when dedupe was skipped. Under Fullsend, say dismiss was not
attempted.
