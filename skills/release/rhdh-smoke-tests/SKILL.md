---
name: rhdh-smoke-tests
description: >-
  Walks RHDH smoke tests: inspect plugin-catalog-index OCI refs first, then Helm
  and Operator in parallel (one namespace each): install the previous GA, upgrade
  to this RC, then if this stream is not the newest, upgrade to the next
  stream's latest GA (skipped across 1.x → 2.x). Picks the Helm chart layout
  by stream major (1.x global.clusterRouterBase + upstream.backstage.appConfig,
  2.x openshift.clusterRouterBase + root appConfig) and sets it on every helm
  command (never --reuse-values). Prompts for an OpenShift console URL and oauth
  token when oc is not logged in. Enables Guest via Helm appConfig
  or an Operator ConfigMap, then verifies pods, Guest sign-in, and extensions
  totalItems. Use for "run the helm smoke tests", "operator RC smoke",
  "parallel helm and operator smoke", "catalog-index smoke", "plugin-catalog-index
  pull", "inspect catalog OCI refs", "clusterRouterBase", "console URL login",
  "upgrade 1.10.3 to 1.10.4 RC", "1.9.8 to 1.9.9 then 1.10", "GA smoke test",
  or "SMOKE_TESTS helm and operator".
compatibility: >-
  oc, helm, python3, podman, skopeo, jq, yq, umoci, opm, timeout (GNU coreutils
  on macOS); a dedicated smoke kubeconfig (not Konflux); an rhdh-plugin-catalog
  checkout with build/scripts/checkIndexRefsPullable.sh.
---

# RHDH Helm and Operator smoke tests

Smoke test after an RC (Quay CI chart / IIB). Catalog-index OCI refs run
**first**. Helm **and** Operator are both mandatory after that. One Helm
namespace and one Operator namespace — the three checks are a chain in that
namespace, not three installs.

This is not full QE, Prow e2e, local compose, or an operator-PR catalog test.

## Route

1. Collect tags. Stop if tags are missing — do not invent CI tags. Require
   `CATALOG_REPO` (rhdh-plugin-catalog checkout that contains
   `build/scripts/checkIndexRefsPullable.sh`) and `INDEX_IMAGE` as the **tag**
   form from the RC announcement (`quay.io/rhdh/plugin-catalog-index:<x.y-N>`).
   The announced digest is for comparison only. Only a **GA** run uses
   `registry.access.redhat.com/rhdh/plugin-catalog-index:${RC_VER}`.
2. Catalog-index OCI check **first**, before any Helm install/upgrade or
   Operator CSV work. Load `workflows/catalog-index.md`. That agent gets
   `CATALOG_REPO` and `INDEX_IMAGE` only (no kubeconfig). Wait until it
   finishes. A catalog fail does not skip Helm/Operator.
3. Establish `oc` (login below). Derive `CLUSTER_ROUTER_BASE` before Helm.
4. Default is an **RC** run. A **GA** run (published chart / OperatorHub `fast`,
   including `fast` ↔ `fast-1.y`) only when the user asked for GA.
5. Follow `/mutation-gate` **once** for both cluster chains (login + Helm +
   Operator). Then launch two agents in the **same turn** (Helm and Operator).
   Do not wait for Helm to finish before launching Operator. Do not run both
   cluster chains in the parent. Do not start them until step 2 has completed.
6. Load `workflows/helm.md` in the Helm agent, `workflows/operator.md` in the
   Operator agent.
7. After every install or upgrade: Guest (below; on the CR at creation for
   Operator), then verify (below), then a live line (below).

| Load when | File |
|---|---|
| Catalog-index OCI (first) | `workflows/catalog-index.md` |
| Helm chain | `workflows/helm.md` |
| Operator chain | `workflows/operator.md` |
| Guest fragment | `assets/app-config-guest.yaml` |
| Helm Guest overlay (1.x) | `assets/helm-values-guest.yaml` |
| Helm Guest overlay (2.x) | `assets/helm-values-guest-2x.yaml` |
| Console URL → router / API | `scripts/cluster_from_console.py` |

`SKILL_DIR` is the directory that contains this `SKILL.md`. The catalog script
lives in the plugin-catalog repo, not under `SKILL_DIR`.

## Cluster login

If `oc whoami` already succeeds, skip the prompt. Prefer the live domain:

```bash
oc get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}'
```

That value is `CLUSTER_ROUTER_BASE` (example:
`apps.ci-ln-ibvnlsb-72292.gcp-2.ci.openshift.org`). Never leave Helm on
`apps.example.com`.

If the user did not supply a kubeconfig, API URL, or working `oc` session,
**stop and ask** for a console URL of this shape:

`https://console-openshift-console.apps.ci-ln-ibvnlsb-72292.gcp-2.ci.openshift.org/`

```bash
python3 "${SKILL_DIR}/scripts/cluster_from_console.py" "${CONSOLE_URL}"
```

Remind them how to mint a token (existing OAuth display page):

1. Open `tokenDisplayUrl` from the script (`https://oauth-openshift.${CLUSTER_ROUTER_BASE}/oauth/token/display`).
2. Display token; paste it once. Do not echo it in plans or logs.
3. `oc login --token=… --server="${apiServer}"`

## The chain (same namespace)

Three checks, one Helm release / one Backstage CR:

1. **Install previous GA** — published chart or OperatorHub `fast`. Verify.
2. **Upgrade to this RC** — Quay `*-CI` chart or IIB. Verify.
3. **Higher-stream** — only when this RC is **not** already the newest stream
   **and** the next stream stays in the same major: upgrade to the **latest
   published GA of the next stream**. Verify. Never exercise `1.x` → `2.x`: the
   2.x chart needs migrated values and its PostgreSQL 18 default breaks an
   in-place upgrade.

Examples:

- Testing **1.10.4 RC**: install `1.10.3` GA, upgrade to `1.10.4` RC. Skip step 3
  — the next stream is `2.1`, a new major.
- Testing **1.9.9 RC**: install `1.9.8` GA, upgrade to `1.9.9` RC, then upgrade
  to the latest `1.10.z` GA (same major).
- Testing a **2.1.1 RC** (newest stream): install the previous `2.1` GA
  (`2.1.0`), upgrade to the RC. Skip step 3.

The chart layout follows the stream major. `1.10.x` and older use the 1.x
`backstage` chart; `2.x` uses the `redhat-developer-hub` chart.

Leave the namespace in place after the chain so it can be inspected.

Operator OLM Subscription is cluster-wide (`rhdh-operator`) and its CSV is
copied into every namespace. Helm and Operator chains can share a cluster; do
not run two Operator CSV targets at once. One cluster per stream: remove the
other stream's Subscription/CSV/CatalogSources first (mixed `1.10` deployments
and a `2.1` operator break both chains). Never use `rhdh` as a chain namespace —
the IIB lives there and CatalogSources point at it.

Each cluster subagent gets absolute `SKILL_DIR`, `KUBECONFIG`, tags, namespace, and
(Helm only) `CLUSTER_ROUTER_BASE` with the `ROUTER_KEY` / `GUEST_VALUES` layout
pair. The catalog agent gets `CATALOG_REPO` and `INDEX_IMAGE` only.

## Shared setup

```bash
export KUBECONFIG=/path/to/smoke.kubeconfig
oc whoami

# tags from Slack / Quay / charts.openshift.io — do not guess
PREV_GA=1.10.3
RC_CHART=1.10-NNN-CI
RC_VER=1.10.4
STREAM=1.10
STREAM_SLUG=${STREAM//./-}         # namespaces cannot contain dots
NEXT_GA=            # e.g. 1.10.3 when testing 1.9.9; omit when newest or new major
NEXT_STREAM=        # e.g. 1.10 when testing 1.9; 2.1 when testing 1.10 (skipped)
NS_HELM=rhdh-${STREAM_SLUG}-helm
NS_OP=rhdh-${STREAM_SLUG}-op
CLUSTER_ROUTER_BASE=apps.example.cluster
CATALOG_REPO=/path/to/rhdh-plugin-catalog

# RC tag form from the announcement (GA only: registry.access.redhat.com/…:${RC_VER})
INDEX_IMAGE=quay.io/rhdh/plugin-catalog-index:1.10-170

# Helm chart layout follows the stream major: 1.x backstage chart, 2.x new chart
if [ "${RC_VER%%.*}" -ge 2 ]; then
  ROUTER_KEY=openshift.clusterRouterBase
  GUEST_VALUES="${SKILL_DIR}/assets/helm-values-guest-2x.yaml"
else
  ROUTER_KEY=global.clusterRouterBase
  GUEST_VALUES="${SKILL_DIR}/assets/helm-values-guest.yaml"
fi
```

## Guest enablement

Guest is off by default. Helm: on every install or upgrade, before verify.
Operator: before the CR exists (below), not after it starts.

**Helm — chart `appConfig`.** Pass `-f "${GUEST_VALUES}"` and
`--set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"` on the install and every
`helm upgrade`. `${ROUTER_KEY}` / `${GUEST_VALUES}` follow the chart layout:
1.x `global.clusterRouterBase` + `upstream.backstage.appConfig`, 2.x
`openshift.clusterRouterBase` + root `appConfig`. Do not use `--reuse-values`
(it pins GA image digests). Do not `oc create configmap` and do not use
`extraAppConfig`.

On 2.x, auth providers are dynamic plugins: `helm-values-guest-2x.yaml` also
enables `ref://backstage-plugin-auth-backend-module-guest-provider`.
`auth.providers.guest` alone does not register Guest, so sign-in shows none and
verify reports Guest missing. `dynamicPlugins.plugins` replaces the chart list
wholesale (the chart default is empty); `dynamicPlugins.includes` is separate.

**Operator — ConfigMap and Backstage CR.** Create the `app-config-guest`
ConfigMap **before** the CR and reference it at creation. Patching a running CR
while its first pod starts races two backends on DB migrations
(`relation "knex_migrations_lock" does not exist`). Patch only after
`oc -n "${NS_OP}" rollout status deploy/backstage-redhat-developer-hub` succeeds.

2.x also needs the Guest plugin in the CR: create it as `v1alpha5` with
`spec.application.dynamicPlugins` (inline plugins exist only in `v1alpha5`,
`workflows/operator.md`). 1.x is unchanged — Guest is built in.

```bash
oc -n "${NS_OP}" create configmap app-config-guest \
  --from-file=app-config-guest.yaml="${SKILL_DIR}/assets/app-config-guest.yaml" \
  --dry-run=client -o yaml | oc apply -f -
```

The CR spec then carries
`application.appConfig.configMaps: [{name: app-config-guest}]` from the start
(`workflows/operator.md`). Patching an existing CR instead:
`{"spec":{"application":{"appConfig":{"configMaps":[{"name":"app-config-guest"}]}}}}`
— after rollout, not during. A later patch updates the
`backstage-dynamic-plugins-<cr>` ConfigMap but does not roll the Deployment (no
checksum annotation): run
`oc -n "${NS_OP}" rollout restart deploy/backstage-redhat-developer-hub` and
wait, or the plugin never installs.

## Verify

`scripts/verify_ns.py --namespace "${NS}"` after Guest. Fail on
`ImagePullBackOff`, `CrashLoopBackOff`, `OOMKilled`, or 401/403 in
`install-dynamic-plugins`. 504 right after install = still starting.

Report `Total items` from `/api/extensions/packages` (`totalItems`, not a JSON
array). Fail when the catalog is empty or Guest is missing. A populated catalog
under 100 is not a failure; pass `--min-packages` only when you expect a larger
catalog.

UI: Administration → Extensions → Catalog must not be empty.

## Live lines

After the catalog script, print one line (prefix `Catalog:`). When the script
reports failures, keep its **Could not pull** table in the transcript. Do not
expect a passing table unless the script was run with `--debug` (passing table
precedes failures in that mode). After each install or upgrade + verify, print
one line (prefix `Helm:` or `Operator:`). Use real tags.

- `Catalog: inspected N unique refs from plugin-catalog-index:1.10-170`
- `Helm: deployed older version 1.10.3`
- `Helm: deployed latest CI version 1.10.4 RC`
- `Helm: deployed higher-stream GA 1.10.3`
- Same shapes with `Operator:` (CSV/channel when that is what was installed)

Failure: same sentence, then `FAILED` and the reason. Skip:
`Helm: skipped higher-stream (this stream is newest)` or
`Helm: skipped higher-stream (1.x → 2.x not exercised)`.

## Gotchas

- Empty Operator CatalogSource: wait for a new IIB; do not proceed.
- GA images must be `registry.redhat.io/rhdh/…`. Quay `*-CI` after a "GA" step
  means the install is still on RC tags.
- Run `helm repo update` before any version lookup: a stale local index listed a
  newer GA than the one you meant to install.
- An RC tag usually does not exist on `registry.access.redhat.com`; use the
  Quay ref from the announcement.
- arm64 host: skopeo needs `--override-arch amd64 --override-os linux`, and the
  external catalog script needs GNU `timeout` plus a temporary `podman` shim
  that adds `--arch amd64` to `podman pull` (the index is linux/amd64 only;
  unpacked, never executed). Do not edit the script.
- Mixed streams on one cluster break both chains (the operator is AllNamespaces
  and copies its CSV everywhere). Remove the other stream's Subscription, CSV,
  and CatalogSources first.
- `rhdh` is the IIB namespace that CatalogSources point at; deleting it breaks
  them. Never use it as a chain namespace.
- The 2.x chart silently ignores `global.*` and `upstream.*` keys, so a 2.x
  install given 1.x values routes on `apps.example.com`. Confirm the layout with
  `helm show values` before the first install.
- 2.x defaults PostgreSQL to 18; an in-place `1.x` → `2.x` upgrade is skipped,
  not debugged.
- 2.x Guest is a dynamic plugin (`ref://backstage-plugin-auth-backend-module-guest-provider`);
  app-config alone leaves sign-in without Guest.
- Patching a Backstage CR later does not roll its Deployment, so a new dynamic
  plugin never installs. `oc rollout restart deploy/backstage-<cr>` after.
- Helm Guest via `extraAppConfig` fights the chart-generated `appConfig`.
- Helm `--reuse-values` keeps GA image digests on an RC upgrade.
- Catalog UI warning `spec.backstage` additionalProperty `author` is not
  `packages-low`.
- Index field is `registryReference`, not `oci://…!package`. Inspect as written.
- `checkIndexUpToDate.sh` (git vs latest tags) is not this smoke.
- Catalog script prints failure tables only by default; `--debug` adds passing refs.
- `tree` is human debug only; the catalog script does not require it.

## Completion

After catalog and both cluster agents finish, print this table (Status first,
fixed-width column). **Seven** rows; catalog is **row 1**. Higher-stream stays
`⚠️ skip` when this stream is newest or the next stream crosses a major, with
that reason after the test name. Do not drop a row. Substitute real versions.
Failed: `❌ fail` and put the reason after the test name in column two.

```
| Status     | Smoke Test |
|:-----------|:-----------|
| ✅ pass | Inspect catalog-index OCI refs quay.io/rhdh/plugin-catalog-index:1.10-170 |
| ✅ pass | Install Helm Previous GA 1.10.3 |
| ✅ pass | Upgrade Helm RC 1.10-170-CI |
| ⚠️ skip | Upgrade Helm higher-stream (1.x → 2.x not exercised) |
| ✅ pass | Install Operator Previous GA 1.10.3 |
| ✅ pass | Install Operator RC v1.10.4 |
| ⚠️ skip | Upgrade Operator higher-stream (1.x → 2.x not exercised) |
```

If Markdown collapses padding, use HTML `<colgroup><col style="width:11em"><col></colgroup>`.

Name the Guest method under the table (Helm `appConfig` vs Operator ConfigMap),
not as an eighth row. A step that never ran because an earlier write was refused
is skipped, not omitted.
