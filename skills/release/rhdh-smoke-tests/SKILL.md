---
name: rhdh-smoke-tests
description: >-
  Walks RHDH smoke tests for an RC or a published GA release: inspect
  plugin-catalog-index OCI refs first, then Helm and Operator in parallel (one
  namespace each): install the previous GA, upgrade to the target version, then
  the next stream's latest GA if not newest (never 1.x → 2.x). Mode picks
  targets: RC = Quay CI chart x.y-N-CI; GA = published chart, OperatorHub
  redhat-operators. Helm values follow the stream major (1.x
  global.clusterRouterBase + upstream.backstage.appConfig, 2.x
  openshift.clusterRouterBase + root appConfig). Enables Guest via Helm appConfig
  or Operator ConfigMap, then verifies pods, Guest sign-in, and extensions
  totalItems. Use for "run the helm smoke tests", "operator RC smoke",
  "parallel helm and operator smoke", "catalog-index smoke", "plugin-catalog-index
  pull", "inspect catalog OCI refs", "clusterRouterBase", "console URL login",
  "upgrade 1.10.3 to 1.10.4 RC", "1.9.8 to 1.9.9 then 1.10", "GA smoke test",
  "z-stream smoke", "smoke test 2.1.0", or "SMOKE_TESTS helm and operator".
compatibility: >-
  oc, helm, python3, podman, skopeo, jq, yq, umoci, opm, timeout (GNU coreutils
  on macOS); a dedicated smoke cluster login (not Konflux); an rhdh-plugin-catalog
  checkout with build/scripts/checkIndexRefsPullable.sh.
allowed-tools: Bash(oc:*) Bash(helm:*) Bash(python3:*) Bash(curl:*) Bash(jq:*) Bash(skopeo:*) Bash(podman:*) Bash(yq:*) Bash(opm:*) Bash(umoci:*) Read WebFetch
---

# RHDH Helm and Operator smoke tests

Smoke test a target RHDH version: an **RC** (Quay CI chart / IIB) or a published
**GA** (released chart / OperatorHub). Catalog-index OCI refs run **first**.
Helm **and** Operator are both mandatory after that. One Helm namespace and one
Operator namespace — the three checks are a chain in that namespace, not three
installs.

This is not full QE, Prow e2e, local compose, or an operator-PR catalog test.

## Route

1. Collect inputs and pick `MODE`. Stop if an input is missing — do not invent CI
   tags. Require `CATALOG_REPO` (rhdh-plugin-catalog checkout with
   `build/scripts/checkIndexRefsPullable.sh`), `TARGET_VER` (release tag `x.y.z`
   under test) and the announced `INDEX_DIGEST`. `MODE=rc` when the user gives CI
   tags (Quay chart `x.y-N-CI`, IIB, `quay.io/rhdh/plugin-catalog-index:x.y-N`
   index build — chart and index builds differ); `MODE=ga` when the target is a
   published release (`openshift-helm-charts/redhat-developer-hub`, OperatorHub
   `redhat-operators`). Stop and ask when it is unclear. `MODE=rc` also requires
   the announced hub digest `HUB_DIGEST`, and takes `OPERATOR_DIGEST` and
   `BUNDLE_DIGEST` when the announcement lists them: tags and the IIB move, so
   only these digests prove the RC build was the one installed. Copy them from
   the announcement (or `/rhdh-rc-verify` `smoke-inputs`); never from Quay.
2. Catalog-index OCI check **first**, before any Helm install/upgrade or
   Operator CSV work. Load `workflows/catalog-index.md`. That agent gets
   `MODE`, `CATALOG_REPO`, `INDEX_TAG`, `TARGET_VER` and `INDEX_DIGEST` only (no
   cluster access). Wait until it finishes. A catalog fail does not skip
   Helm/Operator.
3. Establish `oc` (login below). Derive `CLUSTER_ROUTER_BASE` before Helm.
   Resolve `PREV_GA`, `NEXT_STREAM` and `NEXT_GA` (Resolve the chain versions).
4. Follow `/mutation-gate` **once** for both cluster chains (login + Helm +
   Operator). Then launch two agents in the **same turn** (Helm and Operator).
   Do not wait for Helm to finish before launching Operator. Do not run both
   cluster chains in the parent. Do not start them until step 2 has completed.
5. Load `workflows/helm.md` in the Helm agent, `workflows/operator.md` in the
   Operator agent.
6. After every install or upgrade: Guest (below; on the CR at creation for
   Operator), then verify (below), then a live line (below).

| Load when | File |
|---|---|
| Catalog-index OCI (first) | `workflows/catalog-index.md` |
| Helm chain | `workflows/helm.md` |
| Operator chain | `workflows/operator.md` |
| Guest fragment | `assets/app-config-guest.yaml` |
| Helm Guest overlay (1.x) | `assets/helm-values-guest-1.y.yaml` |
| Helm Guest overlay (2.x) | `assets/helm-values-guest-2.y.yaml` |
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

If the user did not supply a cluster login, API URL, or working `oc` session,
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

1. **Install previous GA** — published chart or OperatorHub `redhat-operators`.
   Verify.
2. **Upgrade to the target version** — `MODE=rc`: Quay CI chart or IIB;
   `MODE=ga`: published chart or `redhat-operators`. Verify.
3. **Higher-stream** — only when the target is **not** already the newest stream
   **and** the next stream stays in the same major: upgrade to the **latest
   published GA of the next stream**. Verify. Never exercise `1.x` → `2.x`: the
   2.x chart needs migrated values and its PostgreSQL 18 default breaks an
   in-place upgrade.

Each step is **one** customer-equivalent action that carries all of its config:
one `helm install/upgrade` with the values file, or for the Operator one
Subscription/InstallPlan approval and the Backstage CR created once with its
Guest ConfigMap. No follow-up patches or rollout restarts — an extra restart is a
finding, not a workaround.

Examples:

- Testing **1.10.4** (RC `1.10-N-CI`): install `1.10.3` GA, upgrade to `1.10.4`.
  Skip step 3 — the next stream is `2.1`, a new major.
- Testing **1.9.9** (RC): install `1.9.8` GA, upgrade to `1.9.9`, then upgrade to
  the latest `1.10.z` GA (same major).
- Testing a **2.1.1** (newest stream): install the previous `2.1` GA (`2.1.0`),
  upgrade to the target. Skip step 3.

The chart layout follows the stream major. Both are published as
`redhat-developer-hub`: 1.x is the old `global`/`upstream` layout (vendored
Backstage subchart), 2.x the `openshift`/root-`appConfig` layout.

Leave the namespace in place after the chain so it can be inspected.

Operator OLM Subscription is cluster-wide (`rhdh-operator`) and its CSV is
copied into every namespace. The chain keeps `installPlanApproval: Manual` and
approves exactly one intended CSV per step (`PREV_CSV`, `TARGET_CSV`,
`NEXT_GA_CSV`): with Automatic approval OLM jumps from the previous GA straight
to the channel head, so the previous-GA step would never be verified.
`workflows/operator.md` owns the commands. Helm and Operator chains can share a
cluster; do not run two Operator CSV targets at once. One cluster per stream:
remove the other stream's Subscription/CSV/CatalogSources first (mixed `1.10`
deployments and a `2.1` operator break both chains). Never use `rhdh` as a chain
namespace — the IIB lives there and CatalogSources point at it.

Two chain exceptions:

- **Operator lands on the channel head only.** A GA target that is not the
  current head of `fast-${STREAM}` (`1.10.4` after `1.10.6` shipped) cannot be
  smoked on the Operator chain: the target step reports
  `⚠️ skip (not the channel head)` without running the upgrade script, and the
  higher-stream step skips because it starts from the target. Step 1 keeps its
  real result. Helm still pins the exact chart.
- **First GA of a stream** (`x.y.0`, e.g. `2.1.0`) has no in-stream previous GA,
  and `1.x` → `2.x` is never exercised: install the target fresh instead — Helm
  `helm install` of the target chart, Operator Subscription with
  `startingCSV: ${TARGET_CSV}` approved by
  `operator_upgrade.py --target-csv ${TARGET_CSV}` — and mark the "Install …
  previous GA" rows `⚠️ skip (first GA of the stream)`.

Each cluster subagent gets absolute `SKILL_DIR`, the dedicated smoke `oc` login
file from Shared setup (never the user's default or Konflux one), `MODE`, tags,
namespace, the resolved chain versions, the announced digests it asserts (Helm:
`HUB_DIGEST`, `INDEX_DIGEST`; Operator: `HUB_DIGEST`, `OPERATOR_DIGEST`,
`BUNDLE_DIGEST`), and (Helm only) `CLUSTER_ROUTER_BASE` with the `ROUTER_KEY` /
`GUEST_VALUES` layout pair. A subagent shell does not inherit the parent's
environment: each one runs the Shared setup `export` line for that file before
its first `oc` or `helm` command. The catalog agent gets `MODE`, `CATALOG_REPO`,
`INDEX_TAG`, `TARGET_VER` and `INDEX_DIGEST` only.

## Shared setup

Use a config file of your own for the smoke login: `oc login` rewrites the
current context of whichever config it uses, and this file is also what each
Helm/Operator subagent gets, so parallel chains never touch (or inherit) the
user's default or Konflux login.

```bash
export KUBECONFIG=/path/to/smoke.kubeconfig
oc whoami

# tags from Slack / Quay / charts.openshift.io — do not guess
MODE=rc             # rc: CI tags given; ga: published release
STREAM=1.10
STREAM_SLUG=${STREAM//./-}         # namespaces cannot contain dots
TARGET_VER=1.10.NNN                # x.y.z under test
PREV_GA=1.10.NNN                   # previous z of this stream; none for x.y.0
NEXT_STREAM=        # resolved below; empty when newest or the next is a new major
NEXT_GA=            # resolved below; latest published GA of NEXT_STREAM
NS_HELM=rhdh-${STREAM_SLUG}-helm
NS_OP=rhdh-${STREAM_SLUG}-op
CLUSTER_ROUTER_BASE=apps.example.cluster
CATALOG_REPO=/path/to/rhdh-plugin-catalog

# MODE picks the chart and index refs; their build numbers differ
if [ "${MODE}" = rc ]; then
  TARGET_CHART=1.10-NNN-CI                    # Quay CI chart tag (keep -CI)
  CHART_REF=oci://quay.io/rhdh/chart
  INDEX_TAG=quay.io/rhdh/plugin-catalog-index:1.10-MMM   # index build
else
  TARGET_CHART=${TARGET_VER}                  # published chart version
  CHART_REF=openshift-helm-charts/redhat-developer-hub
  INDEX_TAG=registry.access.redhat.com/rhdh/plugin-catalog-index:${TARGET_VER}
fi
INDEX_DIGEST=sha256:…               # announced; compare with INDEX_TAG
HUB_DIGEST=sha256:…                 # rc: announced hub (manifest list); required
OPERATOR_DIGEST=sha256:…            # rc: announced operator; empty if not announced
BUNDLE_DIGEST=sha256:…              # rc: announced operator-bundle; empty if not announced

# Operator CSVs: workflows/operator.md approves exactly one per step
PREV_CSV=rhdh-operator.v${PREV_GA}
TARGET_CSV=rhdh-operator.v${TARGET_VER}
NEXT_GA_CSV=${NEXT_GA:+rhdh-operator.v${NEXT_GA}}   # empty on the newest stream

# Helm chart layout follows the stream major: 1.x backstage chart, 2.x new chart
if [ "${TARGET_VER%%.*}" -ge 2 ]; then
  ROUTER_KEY=openshift.clusterRouterBase
  GUEST_VALUES="${SKILL_DIR}/assets/helm-values-guest-2.y.yaml"
else
  ROUTER_KEY=global.clusterRouterBase
  GUEST_VALUES="${SKILL_DIR}/assets/helm-values-guest-1.y.yaml"
fi
```

## Resolve the chain versions

After login, before the mutation gate. A caller such as `/rhdh-rc-verify`
passes `PREV_GA` as `x.y.(z-1)` and leaves `NEXT_STREAM` / `NEXT_GA` empty:
resolve and confirm them from the published chart repo and `redhat-operators`,
never from memory.

```bash
helm repo add openshift-helm-charts https://charts.openshift.io/ 2>/dev/null || true
helm repo update openshift-helm-charts
PUBLISHED=$(helm search repo openshift-helm-charts/redhat-developer-hub --versions -o json \
  | jq -r '.[] | select(.name == "openshift-helm-charts/redhat-developer-hub") | .version')
MAJOR=${STREAM%%.*}
CANDIDATE="${MAJOR}.$(( ${STREAM#*.} + 1 ))"
NEXT_GA=$(grep -E "^${CANDIDATE//./\\.}\.[0-9]+$" <<< "${PUBLISHED}" | sort -V | tail -1)
NEXT_STREAM=${NEXT_GA:+${CANDIDATE}}
grep -qE "^$(( MAJOR + 1 ))\." <<< "${PUBLISHED}" && echo "a newer major is published"
[ -z "${PREV_GA}" ] || grep -qx "${PREV_GA}" <<< "${PUBLISHED}" \
  || echo "PREV_GA ${PREV_GA} is not a published chart" >&2

oc get packagemanifests -n openshift-marketplace -l catalog=redhat-operators -o json \
  | jq -r '.items[] | select(.metadata.name == "rhdh") | .status.channels[]
           | "\(.name) head=\(.currentCSV) entries=\([.entries[]?.name] | join(","))"'
```

- `NEXT_GA` set: the Operator `fast-${NEXT_STREAM}` head must be
  `rhdh-operator.v${NEXT_GA}`. The chart and the operator ship separately; if
  they disagree, stop and ask.
- `NEXT_GA` empty: higher-stream is `⚠️ skip`. The reason is
  `1.x → 2.x not exercised` when a newer major is published, otherwise
  `this stream is newest`.
- `PREV_GA` must be a published chart and an entry of `fast-${STREAM}`;
  otherwise stop and ask. Do not fall back to an older z on your own.

## Guest enablement

Guest is off by default. Helm: on every install or upgrade, before verify.
Operator: in the CR at creation (`workflows/operator.md`).

**Helm — chart `appConfig`.** Pass `-f "${GUEST_VALUES}"` and
`--set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"` on the install and every
`helm upgrade`. `${ROUTER_KEY}` / `${GUEST_VALUES}` follow the chart layout:
1.x `global.clusterRouterBase` + `upstream.backstage.appConfig`, 2.x
`openshift.clusterRouterBase` + root `appConfig`. Do not use `--reuse-values`
(it pins GA image digests). Do not `oc create configmap` and do not use
`extraAppConfig`.

On 2.x, auth providers are dynamic plugins: `helm-values-guest-2.y.yaml` also
enables `ref://backstage-plugin-auth-backend-module-guest-provider`. The
app-config alone does not register Guest, so sign-in shows none and verify
reports Guest missing.

**Operator.** `workflows/operator.md` owns Guest for the CR: ConfigMap first,
then the CR with the 2.x Guest plugin, and the roll rule only for a CR patch
that is unavoidable. Do not repeat that sequence here.

## Verify

`scripts/verify_ns.py --namespace "${NS_HELM}"` for Helm or
`--namespace "${NS_OP}"` for Operator, after Guest. It retries Guest, packages
and `Pending`/`Unschedulable` pods until ok or `--wait-seconds` (600, poll 15s),
and fails fast on `CrashLoopBackOff`, `ImagePullBackOff`/`ErrImagePull`,
`OOMKilled`, or 401/403 in `install-dynamic-plugins`. A still-starting pod
reports `not ready after Ns`. 504 right after install = still starting.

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

- `Catalog: inspected N unique refs from plugin-catalog-index:1.10-NNN`
- `Helm: deployed previous GA 1.10.NNN`
- `Helm: deployed target 1.10.NNN (RC 1.10-NNN-CI, hub sha256:65985a07)` or
  `Helm: deployed target 1.10.NNN (GA)`
- `Helm: deployed higher-stream GA 1.10.NNN`
- Same shapes with `Operator:` (CSV/channel when that is what was installed)

Failure: same sentence, then `FAILED` and the reason. Skip:
`Helm: skipped higher-stream (this stream is newest)` or
`Helm: skipped higher-stream (1.x → 2.x not exercised)`.

## Gotchas

- Empty Operator CatalogSource: wait for a new IIB; do not proceed.
- GA steps: only the hub must be `registry.redhat.io/rhdh/…`. The catalog index
  stays on `registry.access.redhat.com/rhdh/plugin-catalog-index@sha256:…`
  (unauthenticated on purpose, RHDHBUGS-2767). Quay `*-CI` images after a GA
  step mean the install is still on CI tags. Both majors legitimately pull
  `lightspeed-stack-rhel9` and `rhdh-rag-content-rhel9` (the 2.x hub is
  `rhel10`); the database image is `rhel9/postgresql-15` on 1.x and
  `rhel10/postgresql-18` on 2.x.
- Run `helm repo update` before any version lookup: a stale local index listed a
  newer GA than the one you meant to install.
- A CI tag usually does not exist on `registry.access.redhat.com`; use the Quay
  ref from the announcement. Quay chart tags keep `-CI`
  (`quay.io/rhdh/chart:2.1-258-CI`; `2.1-258` does not exist), and the chart and
  index build numbers differ (chart `2.1-258-CI`, index `2.1-134`).
- The announced `quay.io/rhdh/chart@sha256:…` digest is the CI run's chart build
  image index, not a Helm chart, so it never matches the `x.y-N-CI` tag's chart
  digest. Do not compare them; the step-2 hub and `CATALOG_INDEX_IMAGE`
  assertions prove the RC build was installed.
- A catalog-index tag can be re-pushed after the announcement; test the
  announced digest, not the tag (`workflows/catalog-index.md`).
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
- Helm Guest via `extraAppConfig` fights the chart-generated `appConfig`.
- Helm `--reuse-values` keeps GA image digests on a target upgrade.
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
that reason after the test name. Do not drop a row. Substitute real versions; GA
runs use `(GA)` in place of the RC tag. Row 1 names the real `${INDEX_TAG}` (the
`registry.access.redhat.com` form on GA); after a moved-tag run it gets the suffix
`(tag re-pushed; tested announced digest sha256:<first 12>)`. Failed: `❌ fail`
and put the reason after the test name in column two.

An RC target row reports whether the **announced** build ran, not whether
something deployed:

- `✅ pass` needs every digest the workflow asserts to match its announced value
  (or an amd64 child of it): Helm hub and `CATALOG_INDEX_IMAGE`; Operator
  source-IIB bundle, operator, and hub. Name the hub as `hub sha256:<first 8>`
  inside the parentheses.
- A deployed digest that differs is `❌ fail` (`hub sha256:<a> ≠ announced
  sha256:<b>`): the chain installed another build, so the RC is unverified.
- The source IIB carrying another `${TARGET_CSV}` bundle is
  `⚠️ skip (IIB moved: bundle sha256:<a>, announced sha256:<b>)`: a respin or a
  later build replaced the RC in the IIB. It is not a product failure; ask the
  release owner whether a newer RC supersedes this one.
- `OPERATOR_DIGEST` or `BUNDLE_DIGEST` not announced: the Operator target row is
  at best `⚠️ unproven (operator digest not announced; hub matched)`, never
  `✅ pass`.

```
| Status     | Smoke Test |
|:-----------|:-----------|
| ✅ pass | Inspect catalog-index OCI refs quay.io/rhdh/plugin-catalog-index:1.10-NNN |
| ✅ pass | Install Helm previous GA 1.10.NNN |
| ✅ pass | Upgrade Helm target 1.10.NNN (RC 1.10-NNN-CI, hub sha256:65985a07) |
| ⚠️ skip | Upgrade Helm higher-stream (1.x → 2.x not exercised) |
| ✅ pass | Install Operator previous GA 1.10.NNN |
| ✅ pass | Upgrade Operator target 1.10.NNN (RC, hub sha256:65985a07) |
| ⚠️ skip | Upgrade Operator higher-stream (1.x → 2.x not exercised) |
```

If Markdown collapses padding, use HTML `<colgroup><col style="width:11em"><col></colgroup>`.

Name the Guest method under the table (Helm `appConfig` vs Operator ConfigMap),
not as an eighth row. A step that never ran because an earlier write was refused
is skipped, not omitted.
