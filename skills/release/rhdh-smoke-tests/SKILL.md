---
name: rhdh-smoke-tests
description: >-
  Walks RHDH smoke tests for an RC or a published GA release: inspect
  plugin-catalog-index OCI refs first, then Helm and Operator in parallel (one
  namespace each): install the previous GA, upgrade to the target version, then
  the next stream's latest GA if not newest. Crosses a major (1.y → 2.y) only on
  request, keeping PostgreSQL 15, and reports OLM channel heads and upgrade
  hops. RC = Quay CI chart X.Y-N-CI and IIB; GA = published chart, OperatorHub
  redhat-operators. Helm values follow the stream major (1.y global/upstream,
  2.y openshift/root appConfig). Enables Guest, then verifies pods, Guest
  sign-in, and extensions totalItems. Use for "run the helm smoke tests",
  "operator RC smoke", "parallel helm and operator smoke", "catalog-index
  smoke", "inspect catalog OCI refs", "clusterRouterBase", "console URL login",
  "upgrade 1.10.3 to 1.10.4 RC", "1.9.8 to 1.9.9 then 1.10", "upgrade 1.10.9 to
  2.1.1", "is 2.1.1 in fast-2.1", "GA smoke test", "z-stream smoke", "smoke test
  2.1.0", or "SMOKE_TESTS helm and operator".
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
   `build/scripts/checkIndexRefsPullable.sh`), `TARGET_VER` (release tag `X.Y.Z`
   under test) and the announced `INDEX_DIGEST`. `MODE=rc` when the user gives CI
   tags (Quay chart `X.Y-N-CI`, IIB, `quay.io/rhdh/plugin-catalog-index:X.Y-N`
   index build — chart and index builds differ); `MODE=ga` when the target is a
   published release (`openshift-helm-charts/redhat-developer-hub`, OperatorHub
   `redhat-operators`). Stop and ask when it is unclear. `MODE=rc` also requires
   the announced hub digest `HUB_DIGEST`, and takes `OPERATOR_DIGEST` and
   `BUNDLE_DIGEST` when the announcement lists them: tags and the IIB move, so
   only these digests prove the RC build was the one installed. Copy them from
   the announcement (or `/rhdh-rc-verify` `smoke-inputs`); never from Quay.
   Set `XMAJOR=1` only when the user asks for an upgrade from the previous major
   into a 2.y target ("1.10.9 → 2.1.1"); it adds the cross-major chain (below)
   and needs a second cluster for its Operator half.
2. Catalog-index OCI check **first**, before any Helm install/upgrade or
   Operator CSV work. Load `workflows/catalog-index.md`. That agent gets
   `MODE`, `CATALOG_REPO`, `INDEX_TAG`, `TARGET_VER` and `INDEX_DIGEST` only (no
   cluster access). Wait until it finishes. A catalog fail does not skip
   Helm/Operator.
3. Establish `oc` (login below). Derive `CLUSTER_ROUTER_BASE` before Helm.
   Resolve `PREV_GA`, `NEXT_STREAM` and `NEXT_GA`, and print the channel
   evidence (Resolve the chain versions). Read-only; needs no gate.
4. Follow `/mutation-gate` **once** for every cluster write (The gated plan,
   below). Then launch the cluster agents in the **same turn**: Helm and
   Operator, plus cross-major Helm and cross-major Operator when `XMAJOR=1`.
   Do not wait for one chain before launching the next. Do not run cluster
   chains in the parent. Do not start them until step 2 has completed.
5. Load `workflows/helm.md` in the Helm agents, `workflows/operator.md` in the
   Operator agents. The cross-major agents follow the "Cross-major chain"
   section of the same file.
6. After every install or upgrade: Guest (below; on the CR at creation for
   Operator), then verify (below), then a live line (below).

| Load when | File |
|---|---|
| Catalog-index OCI (first) | `workflows/catalog-index.md` |
| Helm chain | `workflows/helm.md` |
| Operator chain | `workflows/operator.md` |
| Guest fragment | `assets/app-config-guest.yaml` |
| Helm Guest overlay (1.y) | `assets/helm-values-guest-1.y.yaml` |
| Helm Guest overlay (2.y) | `assets/helm-values-guest-2.y.yaml` |
| Console URL → router / API | `scripts/cluster_from_console.py` |
| OLM channel heads and upgrade hops | `scripts/channel_graph.py` |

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
   published GA of the next stream**. Verify. This chain never crosses a major;
   `1.y` → `2.y` is the opt-in cross-major chain (below).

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
`redhat-developer-hub`: 1.y is the old `global`/`upstream` layout (vendored
Backstage subchart), 2.y the `openshift`/root-`appConfig` layout.

Leave the namespace in place after the chain so it can be inspected.

Operator OLM Subscription is cluster-wide (`rhdh-operator`) and its CSV is
copied into every namespace. The chain keeps `installPlanApproval: Manual` and
approves exactly one intended CSV per step (`PREV_CSV`, `TARGET_CSV`,
`NEXT_GA_CSV`): with Automatic approval OLM jumps from the previous GA straight
to the channel head, so the previous-GA step would never be verified.
`workflows/operator.md` owns the commands. Helm and Operator chains can share a
cluster; do not run two Operator CSV targets at once. One cluster per stream:
remove the other stream's Subscription/CSV/CatalogSources first (mixed `1.10`
deployments and a `2.1` operator break both chains). That removal is a gated
operation; its commands are in `workflows/operator.md`. Never use `rhdh` as a chain
namespace — the IIB lives there and CatalogSources point at it.

Two chain exceptions:

- **Operator lands on the channel head only.** A GA target that is not the
  current head of `fast-${STREAM}` (`1.10.4` after `1.10.6` shipped) cannot be
  smoked on the Operator chain: the target step reports
  `⚠️ skip (not the channel head)` without running the upgrade script, and the
  higher-stream step skips because it starts from the target. Step 1 keeps its
  real result. Helm still pins the exact chart.
- **First GA of a stream** (`x.y.0`, e.g. `2.1.0`) has no in-stream previous GA:
  skip step 1 and install the target fresh in step 2 — Helm
  `helm upgrade --install` of the target chart; Operator Subscription (GA:
  `redhat-operators` with `startingCSV: ${TARGET_CSV}`; RC: created by the IIB
  installer) approved by `operator_upgrade.py --target-csv ${TARGET_CSV}` — and
  mark the "Install … previous GA" rows `⚠️ skip (first GA of the stream)`. For
  a real upgrade into a new major's first stream, add the cross-major chain.

## Cross-major chain (opt-in)

Only with `XMAJOR=1`, for a 2.y target (RC or GA). It upgrades a published
previous-major GA (`XM_FROM`, e.g. `1.10.9`) to the target in its own namespace
pair (`NS_XM_HELM`, `NS_XM_OP`). Two checks per chain:

1. **Install previous-major GA** `XM_FROM` — the 1.y chart and values, or
   Operator `fast-${XM_FROM_STREAM}`. Verify.
2. **Upgrade cross-major to the target** — keeps PostgreSQL 15. Verify, plus
   the PostgreSQL evidence: same data PVC UID, `SHOW server_version` 15.x, and
   the StatefulSet still on the recorded `postgresql-15` digest.

The chain never migrates PostgreSQL 15 → 18 and never deletes a database PVC.
2.y defaults to `rhel10/postgresql-18`, and a PostgreSQL 15 data directory does
not start on it. That migration is already covered by rhdh CI
(`.ci/pipelines/jobs/upgrade.sh`) and by the rhdh-operator nightly PostgreSQL
upgrade test. The RHDH 2.1 migration guide supports keeping PostgreSQL 15. Helm
pins `postgresql.image.repository: rhel9/postgresql-15` plus the running
digest. The Operator sets `RELATED_IMAGE_postgresql` in the Subscription
`config.env`, which applies cluster-wide. What only this chain covers is the
shipped OLM channel graph and the published chart on a real cluster.

The Operator half needs **its own cluster** (`XM_KUBECONFIG`): the operator is
cluster-wide and OLM never downgrades, so a 1.10 operator cannot share a
cluster with the main chain's 2.y operator. Without a second cluster, both
Operator cross-major rows are `⚠️ skip (no second cluster)`. The Helm half may
share the main cluster. The Operator upgrade approves one InstallPlan per OLM
hop from `channel_graph.py path`. Today the RC IIB needs two hops,
`1.10.9 → 2.1.0 → 2.1.1`, because the 2.1.1 catalog entry's skipRange starts at
2.1.0.

Each cluster subagent gets absolute `SKILL_DIR`, the dedicated smoke `oc` login
file from Shared setup (never the user's default or Konflux one), `MODE`, tags,
namespace, the resolved chain versions, the announced digests it asserts (Helm:
`HUB_DIGEST`, `INDEX_DIGEST`; Operator: `HUB_DIGEST`, `OPERATOR_DIGEST`,
`BUNDLE_DIGEST`), and (Helm only) `CLUSTER_ROUTER_BASE` with the `ROUTER_KEY` /
`GUEST_VALUES` layout pair. Cross-major agents also get `XM_FROM`,
`XM_FROM_STREAM`, `XM_FROM_CSV` and their namespace; the cross-major Operator
agent gets `XM_KUBECONFIG` instead of the main login file. A subagent shell
does not inherit the parent's environment: each one runs the Shared setup
`export` line for its file before its first `oc` or `helm` command. The catalog agent gets `MODE`, `CATALOG_REPO`,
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
TARGET_VER=1.10.NNN                # X.Y.Z under test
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

# Cross-major chain, opt-in for a 2.y target only (Cross-major chain)
XMAJOR=                             # 1 when the user asks for 1.y → 2.y
XM_FROM=1.10.NNN                    # published previous-major GA; resolved below
XM_FROM_STREAM=${XM_FROM%.*}
XM_FROM_SLUG=${XM_FROM_STREAM//./-}
XM_FROM_CSV=rhdh-operator.v${XM_FROM}
NS_XM_HELM=rhdh-${XM_FROM_SLUG}-to-${STREAM_SLUG}-helm
NS_XM_OP=rhdh-${XM_FROM_SLUG}-to-${STREAM_SLUG}-op
XM_KUBECONFIG=/path/to/smoke-xm.kubeconfig   # second cluster, Operator half only

# Helm chart layout follows the stream major: 1.y backstage chart, 2.y new chart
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
passes `PREV_GA` as `X.Y.(Z-1)` and leaves `NEXT_STREAM` / `NEXT_GA` empty:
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
  `1.y → 2.y not exercised` when a newer major is published, otherwise
  `this stream is newest`.
- `PREV_GA` must be a published chart and an entry of `fast-${STREAM}`;
  otherwise stop and ask. Do not fall back to an older z on your own.

### Channel evidence

Always print the OLM channel heads and the upgrade path across the major
boundary, even when no chain crosses it. This is the read-only answer to "can
1.10.9 reach 2.1.1, and are both in their channels?" `channel_graph.py` reads
published bundles from the Red Hat catalog API for this cluster's OCP minor
(`--ocp`), or an RC IIB rendered with `opm render` (`--fbc`). Channel entries
differ per OCP minor: on OCP 4.20, `fast-1.10` stops at 1.10.8.

```bash
OCP_MINOR=$(oc version -o json | jq -r '.openshiftVersion // .releaseClientVersion' | cut -d. -f1,2)
PREV_MAJOR_STREAM=$(grep -E "^$(( MAJOR - 1 ))\." <<< "${PUBLISHED}" | sort -V | tail -1 | cut -d. -f1,2)
NEXT_MAJOR_STREAM=$(grep -E "^$(( MAJOR + 1 ))\." <<< "${PUBLISHED}" | sort -V | head -1 | cut -d. -f1,2)
python3 "${SKILL_DIR}/scripts/channel_graph.py" channels --ocp "${OCP_MINOR}" \
  --channel fast --channel "fast-${STREAM}" \
  ${PREV_MAJOR_STREAM:+--channel "fast-${PREV_MAJOR_STREAM}"} \
  ${NEXT_MAJOR_STREAM:+--channel "fast-${NEXT_MAJOR_STREAM}"}
```

- 2.y target: `XM_FROM` defaults to the `fast-${PREV_MAJOR_STREAM}` head, unless
  the user named a version. It must also be a published chart. Re-run the
  `XM_*` lines of Shared setup after setting it. Then print the
  path into the target. In RC mode the target is only in the IIB, so render it
  (`IIB_REF` as in `workflows/operator.md`):
  `opm render "${IIB_REF}" > "${TMPDIR:-/tmp}/iib.json"` and pass
  `--fbc "${TMPDIR:-/tmp}/iib.json"` instead of `--ocp`.

  ```bash
  python3 "${SKILL_DIR}/scripts/channel_graph.py" path --ocp "${OCP_MINOR}" \
    --channel "fast-${STREAM}" --from "${XM_FROM_CSV}" --to "${TARGET_CSV}"
  ```

- 1.y target with a newer major published: print the path from `${TARGET_CSV}`
  (GA) or the `fast-${STREAM}` head (RC) to the `fast-${NEXT_MAJOR_STREAM}` head.

Print one live line (`Channels: fast-1.10 head 1.10.9, fast-2.1 head 2.1.0;
1.10.9 → 2.1.0 → 2.1.1 (RC IIB)`). Exit 1 from `path` means there is no
upgrade path. That is a finding, so report it under the table. Do not hide it
behind a skip. The catalog entry is what OLM resolves, not the CSV in git. The
2.1.1 RC entry has skipRange `>=2.1.0 <2.1.1` while the release-2.1 CSV says
`>=1.10.0 <2.1.1`. Report such a mismatch to the release owner.

## The gated plan

One `/mutation-gate` approval covers these operations. List each one with its
exact command; drop the ones that do not apply:

- `oc login` for the smoke cluster, and the second cluster when `XMAJOR=1`.
- Helm chain in `${NS_HELM}`, and with `XMAJOR=1` in `${NS_XM_HELM}`: the
  `helm upgrade --install` / `helm upgrade` commands from `workflows/helm.md`.
- Operator chain: Namespace, OperatorGroup, Subscription, InstallPlan
  approvals, Guest ConfigMap and CR (`workflows/operator.md`).
- RC mode only, cluster-wide: the image-registry patch
  (`defaultRoute`/`disableRedirect`) with its recorded original values and the
  revert command, plus the IIB installer.
- Only if another stream's operator is found: its removal, using the exact
  delete commands from `workflows/operator.md` after the discovery output.
  This is destructive.
- `XMAJOR=1`, cluster-wide on the second cluster: the Subscription
  `config.env` `RELATED_IMAGE_postgresql` patch and the CR Guest patch with its
  rollout restart.

## Guest enablement

Guest is off by default. Helm: on every install or upgrade, before verify.
Operator: in the CR at creation (`workflows/operator.md`).

**Helm — chart `appConfig`.** Pass `-f "${GUEST_VALUES}"` and
`--set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"` on the install and every
`helm upgrade`. `${ROUTER_KEY}` / `${GUEST_VALUES}` follow the chart layout:
1.y `global.clusterRouterBase` + `upstream.backstage.appConfig`, 2.y
`openshift.clusterRouterBase` + root `appConfig`. Do not use `--reuse-values`
(it pins GA image digests). Do not `oc create configmap` and do not use
`extraAppConfig`.

On 2.y, auth providers are dynamic plugins: `helm-values-guest-2.y.yaml` also
enables `ref://backstage-plugin-auth-backend-module-guest-provider`. The
app-config alone does not register Guest, so sign-in shows none and verify
reports Guest missing.

**Operator.** `workflows/operator.md` owns Guest for the CR: ConfigMap first,
then the CR with the 2.y Guest plugin, and the roll rule only for a CR patch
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
- `XMAJOR=1`: `Helm: deployed previous-major GA 1.10.NNN` and
  `Helm: deployed cross-major 1.10.NNN → 2.1.NNN (RC 2.1-NNN-CI, hub sha256:65985a07; PostgreSQL 15 kept)`
- Same shapes with `Operator:` (CSV/channel when that is what was installed;
  the cross-major line adds `via 2.1.NNN` when OLM needed an intermediate hop)

Failure: same sentence, then `FAILED` and the reason. Skip:
`Helm: skipped higher-stream (this stream is newest)` or
`Helm: skipped higher-stream (1.y → 2.y not exercised)`.

## Gotchas

- Empty Operator CatalogSource: wait for a new IIB; do not proceed.
- GA steps: only the hub must be `registry.redhat.io/rhdh/…`. The catalog index
  stays on `registry.access.redhat.com/rhdh/plugin-catalog-index@sha256:…`
  (unauthenticated on purpose, RHDHBUGS-2767). Quay `*-CI` images after a GA
  step mean the install is still on CI tags. Both majors legitimately pull
  `lightspeed-stack-rhel9` and `rhdh-rag-content-rhel9` (the 2.y hub is
  `rhel10`); the database image is `rhel9/postgresql-15` on 1.y and
  `rhel10/postgresql-18` on 2.y.
- Run `helm repo update` before any version lookup: a stale local index listed a
  newer GA than the one you meant to install.
- A CI tag usually does not exist on `registry.access.redhat.com`; use the Quay
  ref from the announcement. Quay chart tags keep `-CI`
  (`quay.io/rhdh/chart:2.1-258-CI`; `2.1-258` does not exist), and the chart and
  index build numbers differ (chart `2.1-258-CI`, index `2.1-134`).
- The announced `quay.io/rhdh/chart@sha256:…` digest is the CI run's chart build
  image index, not a Helm chart, so it never matches the `X.Y-N-CI` tag's chart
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
- The 2.y chart silently ignores `global.*` and `upstream.*` keys, so a 2.y
  install given 1.y values routes on `apps.example.com`. Confirm the layout with
  `helm show values` before the first install.
- 2.y defaults PostgreSQL to 18, and a PostgreSQL 15 data directory crash-loops
  on it. The skill never migrates the database. The default chain does not
  cross a major, and the cross-major chain pins PostgreSQL 15. A crash-looping
  DB pod after the cross-major upgrade means the pin did not apply, and that is
  the finding.
- A cross-major X2 verify that runs within ~1h of the upgrade sees the
  previous major's Extensions Catalog rows still served from the retained
  database (171 items on 1.10 → 2.1, not the fresh 69). The hourly
  `extensions-package-provider` refresh then replaces them; after it the
  catalog matches a fresh target install exactly. Not a failure: record the
  count and move on, and do not compare it against a fresh install's count.
- Helm Guest via `extraAppConfig` fights the chart-generated `appConfig`.
- Helm `--reuse-values` keeps GA image digests on a target upgrade.
- Catalog UI warning `spec.backstage` additionalProperty `author` is not
  `packages-low`.
- Index field is `registryReference`, not `oci://…!package`. Inspect as written.
- `checkIndexUpToDate.sh` (git vs latest tags) is not this smoke.
- Catalog script prints failure tables only by default; `--debug` adds passing refs.
- `tree` is human debug only; the catalog script does not require it.

## Completion

After catalog and all cluster agents finish, print this table (Status first,
fixed-width column). **Seven** rows, **eleven** with `XMAJOR=1` (the four
cross-major rows go last); catalog is **row 1**. Higher-stream stays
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
| ⚠️ skip | Upgrade Helm higher-stream (1.y → 2.y not exercised) |
| ✅ pass | Install Operator previous GA 1.10.NNN |
| ✅ pass | Upgrade Operator target 1.10.NNN (RC, hub sha256:65985a07) |
| ⚠️ skip | Upgrade Operator higher-stream (1.y → 2.y not exercised) |
```

With `XMAJOR=1` (here for a 2.1.NNN RC target), append:

```
| ✅ pass | Install Helm previous-major GA 1.10.NNN |
| ✅ pass | Upgrade Helm cross-major 1.10.NNN → 2.1.NNN (RC 2.1-NNN-CI, hub sha256:65985a07; PostgreSQL 15 kept) |
| ✅ pass | Install Operator previous-major GA 1.10.NNN |
| ✅ pass | Upgrade Operator cross-major 1.10.NNN → 2.1.NNN (RC, hub sha256:65985a07; via 2.1.0; PostgreSQL 15 kept) |
```

The same RC digest rules apply to the cross-major upgrade rows. A failed
PostgreSQL check (new PVC UID, server not 15.x, StatefulSet off the recorded
digest, DB crash loop) is `❌ fail` with that reason.

If Markdown collapses padding, use HTML `<colgroup><col style="width:11em"><col></colgroup>`.

Under the table, give the channel evidence: the heads and the path from
Channel evidence. Also name the Guest method (Helm `appConfig` vs Operator
ConfigMap). Neither one is a table row. A step that never ran because an earlier write was refused
is skipped, not omitted.
