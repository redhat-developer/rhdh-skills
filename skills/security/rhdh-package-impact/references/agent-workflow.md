# Agent workflow and reporting


```
Task progress:
- [ ] Resolve workspace (`homepage` or `rhdh`) and `--repo-root`. RHDH core: `--repo redhat-developer/rhdh` ([rhdh-core.md](rhdh-core.md)).
      Catalog Dependabot CVE bumps: Route →
      [bump-catalog-midstream.md](workflows/bump-catalog-midstream.md)
      (alerts `--repo` ≠ catalog `--repo-root`; `--no-dedupe`; re-export).
- [ ] Ensure GITHUB_TOKEN / GH_TOKEN is in the process environment (or use
      `--alerts-json`) — NOT gh, --token, or git credential helpers; never
      commit credentials
- [ ] If bumping interactively: `prepare-workspace-bump.js <workspace>`
      (fetch upstream/main, checkout -B chore/<workspace>-cve-bumps).
      Release trains: `--base release-X.Y` from a worktree of
      `upstream/release-X.Y` (not a merged PR branch). On Fullsend:
      `prepare-workspace-bump.js --verify-only` (or omit reset;
      auto-selected when FULLSEND_OUTPUT_DIR is set). Use `--dry-run` to preview.
- [ ] Run list-dependabot-packages.js <workspace> [--json] → package list
      (REST, or `--alerts-json` when a runner snapshot is staged)
- [ ] Prefer check-dependabot-patch-status.js <workspace> (markdown table default;
      pass `--alerts-json` under Fullsend). OR classify-cve-source.js <workspace> pkg…
- [ ] Report classifications to the user as a markdown table (required)
- [ ] Call out RUNNER_ONLY / PLUGIN_DEV_ONLY / WORKSPACE_DEV_ONLY / PATCHED_EXCEPT_RUNNER / PROD_PATCHED_DEV_UNPATCHED vs PLUGIN_PROD remaining
- [ ] If packages need bumping: `bump-workspace-packages.js <workspace> [package…]` for
      bare `yarn up -R` + `yarn install` (+ `yarn dedupe` on plugins only) +
      CVE summary table.
      Under Fullsend, pass `--alerts-json` with the staged snapshot (no PAT in sandbox).
      Known no-major-bump packages (`http-proxy-middleware`) are re-pinned if
      they jump majors. Allowlisted leftovers (see `ancestor-allowlist.js`) are
      ancestor-bumped automatically when a CVE-vulnerable resolved version
      remains; only lockfile dependents are bumped, and incomplete runs
      restore yarn.lock plus package.json. `react-router` /
      `react-router-dom` are co-bumped and aligned to the same patch when
      either is in the bump set.
      Do **not** run `bump-package-ancestors.js` for other packages unless the
      user explicitly asks.
      Re-run `check-dependabot-patch-status.js` afterward if needed
- [ ] Complex bumps (e.g. `fast-xml-parser`): handle manually — do not use the script for
      dual-major, `yarn set resolution`, or targeted non-`-R` parent updates.
      Never bump `@backstage/*` or `@backstage-community/*`.
- [ ] If opening a PR: `bump-workspace-packages.js --json | format-bump-pr.js`
      (`--base release-X.Y` when on a release train; Fullsend may omit and
      infer from HEAD) for Fully fixed / Partial leftovers / Unchanged tables.
      Preview the body before `gh pr create`.
      Title: `fix(<workspace>): bump yarn.lock packages for Dependabot CVEs`
      (rhdh core: `fix(deps): …`; release: `[release-X.Y] fix(deps): …`).
      No Test plan, no skipped-packages section.
      On release-1.10, confirm `dualLockfile` ran for the same package list.
- [ ] If user asks to dismiss (interactive Cursor only — never under Fullsend):
  dry-run close script, then --close without --yes (runner package.json only
  for PATCHED_EXCEPT_RUNNER; note SBOM bump for PLUGIN_DEV / WORKSPACE_DEV).
  Under Fullsend (`FULLSEND_OUTPUT_DIR` set): do not call
  `close-dependabot-alerts.js`; report dismiss candidates only.
```

### Decision

| Situation | Action |
|-----------|--------|
| Aggregate exactly `RUNNER` / verdict `RUNNER_ONLY` | Package-level dismiss OK (interactive) |
| Aggregate exactly `PLUGIN_DEV` / verdict `PLUGIN_DEV_ONLY` | Package-level dismiss OK; recommend bump for SBOM hygiene |
| Aggregate exactly `WORKSPACE_DEV` / verdict `WORKSPACE_DEV_ONLY` | Package-level dismiss OK; recommend bump for SBOM hygiene |
| Verdict `PATCHED_EXCEPT_RUNNER` / `safeToDismissRunnerAlerts` | Dismiss **only** runner `package.json` alerts |
| Verdict `PROD_PATCHED_DEV_UNPATCHED` | Prod paths patched; unpatched lockfile lines are dev/runner/tooling — prefer SBOM/dev bump or stale lockfile refresh; do not treat as open PLUGIN_PROD work unless `patched_prod=no` |
| Open `PLUGIN_PROD` alerts remain / unpatched lockfile | Bump with `bump-workspace-packages.js` (auto ancestor-bumps allowlisted leftovers); other ancestor bumps only if the user asks |
| Open `PLUGIN_PROD` alerts remain | Fix prod; do not dismiss plugin alerts |
| Aggregate exactly `CORE_DEV` / verdict `CORE_DEV_ONLY` | Package-level dismiss OK; recommend bump for SBOM hygiene |
| Verdict `CORE_PROD_ALERTS_REMAIN` | Fix shipped RHDH packages; do not dismiss |
| Mixed labels (not exact `RUNNER` / `PLUGIN_DEV` / `CORE_DEV` / `WORKSPACE_DEV`) | **Do not dismiss** at package level |
| `UNKNOWN` / `NEEDS_REVIEW` | Dig into `yarn why`; do not dismiss |

## Report back

Present assessment results primarily as a **markdown table**. Prefer the script table output from `check-dependabot-patch-status.js` (default) or `classify-cve-source.js` (multi-package / `--table`).

Minimum classification table columns:

| package | classification | verdict / impact | notes |
|---------|----------------|------------------|-------|

Full patch-status table columns (from script): `package`, `classification`, `verdict`, `patched_prod`, `patched_lockfile`, `prod_alerts`, `runner_alerts`, `safe_dismiss_pkg`, `safe_dismiss_runner`, `prod_resolved`, `resolved`, `first_patched`.

`patched_prod` / `prod_resolved` come from `resolve-versions-by-path.js`, which walks `yarn why -R` trees rooted at published plugins and splits versions on production dependency paths vs plugin `devDependencies`, runners, and workspace tooling. When `yarn why -R` truncates deep transitive chains, `prod_resolved` may be empty even though aggregate classification includes `PLUGIN_PROD` — use `yarn why` + classify plugin list in that case.

Also include:

| Field | Source |
|-------|--------|
| Workspace | input |
| Packages assessed | `list-dependabot-packages.js` (or user-supplied list) |
| Alert count / manifests | list script `--json` |
| Classification table | `check-dependabot-patch-status.js` (default) or `classify-cve-source.js --table` |
| Runner-only packages | `classification === "RUNNER"` |
| Plugin-dev-only packages | `classification === "PLUGIN_DEV"` — dismiss OK; note SBOM bump follow-up |
| Workspace-dev-only packages | `classification === "WORKSPACE_DEV"` — dismiss OK; note SBOM bump follow-up |
| Safe dismiss package-level | `safeToDismissPackageLevel` |
| Safe dismiss runner alerts | `safeToDismissRunnerAlerts` |
| Dismiss candidates | policy A/B/C above |
| Bump result | `bump-workspace-packages.js --json`: `versionsBefore`, `versionsAfter`, `status`, `remaining`, `cvesFixed`, `openCves` |
| PR body tables | `format-bump-pr.js` from bump `--json` (Fully fixed / Partial leftovers / Unchanged) |

