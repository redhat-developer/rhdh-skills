# Helm smoke chain

One namespace, one release `redhat-developer-hub`. Each step is **one**
`helm` command: this chart version, Guest `-f "${GUEST_VALUES}"`, and
`--set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"`. Do not pass
`--reuse-values` — that pins GA hub / catalog-index / Lightspeed digests over
the RC chart and forces a second upgrade. Then verify.

`${CLUSTER_ROUTER_BASE}` is the live ingress domain (not `apps.example.com`).
Parent derived it before launching this agent. `${ROUTER_KEY}` and
`${GUEST_VALUES}` are the chart layout for this stream (SKILL.md "Shared setup"):
1.x `global.clusterRouterBase` + `assets/helm-values-guest.yaml`, 2.x
`openshift.clusterRouterBase` + `assets/helm-values-guest-2x.yaml`.

```bash
helm repo add openshift-helm-charts https://charts.openshift.io/
helm repo update
NS="${NS_HELM}"
```

Resolve `${PREV_GA}` / `${NEXT_GA}` after this update, not before: a stale local
index reports an older GA as newest.

Before the first install, confirm the layout from the RC chart (GA run:
`${RC_VER}` from `openshift-helm-charts/redhat-developer-hub`):

```bash
helm show values oci://quay.io/rhdh/chart --version "${RC_CHART}" \
  | grep -qE '^openshift:' && LAYOUT=2x || LAYOUT=1x
echo "layout ${LAYOUT} stream ${STREAM} ROUTER_KEY=${ROUTER_KEY} GUEST_VALUES=${GUEST_VALUES}"
```

Stop when `LAYOUT` disagrees with the stream major (`1x` for `1.x`, `2x` for
`2.x`): the chart and the values do not match and the Route would fall back to
`apps.example.com`.

Fail the chain if an upgrade rolls back, CrashLoops, or Guest/catalog breaks.

After each verify, print a live line (`Helm: deployed …` or `FAILED`).

## RC (default)

### 1. Install previous GA

```bash
helm install redhat-developer-hub openshift-helm-charts/redhat-developer-hub \
  --version "${PREV_GA}" --namespace "${NS}" --create-namespace \
  -f "${GUEST_VALUES}" \
  --set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"
```

`${PREV_GA}` must share this stream's major. A previous GA from another major
uses the other layout — stop and ask, do not reuse these values.

Then verify. Live: `Helm: deployed older version ${PREV_GA}`.

### 2. Upgrade to this RC

```bash
helm upgrade redhat-developer-hub oci://quay.io/rhdh/chart --version "${RC_CHART}" \
  -n "${NS}" \
  -f "${GUEST_VALUES}" \
  --set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"
oc -n "${NS}" rollout status deploy/redhat-developer-hub
```

Then verify. Images may be Quay `*-CI` on this step. Live:
`Helm: deployed latest CI version ${RC_VER} RC` (include `${RC_CHART}`).

### 3. Higher-stream (older branch only)

Skip when this RC is already the newest stream. Skip when the next stream
crosses a major (`1.x` → `2.x`): the 2.x chart needs migrated values and its
PostgreSQL 18 default breaks an in-place upgrade. Target the latest
**published** GA of `${NEXT_STREAM}` (`${NEXT_GA}`), not a CI tag. Live skip:
`Helm: skipped higher-stream (this stream is newest)` or
`Helm: skipped higher-stream (1.x → 2.x not exercised)`.

```bash
helm upgrade redhat-developer-hub openshift-helm-charts/redhat-developer-hub \
  --version "${NEXT_GA}" -n "${NS}" \
  -f "${GUEST_VALUES}" \
  --set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"
oc -n "${NS}" rollout status deploy/redhat-developer-hub
```

Then verify. Images must be `registry.redhat.io/rhdh/…`. Live:
`Helm: deployed higher-stream GA ${NEXT_GA}`.

## GA run (only if asked)

Same three steps in `${NS_HELM}`. Step 2 uses `--version "${RC_VER}"` from
`openshift-helm-charts/redhat-developer-hub` instead of `oci://quay.io/rhdh/chart`.
Every step must pull `registry.redhat.io/rhdh/…`. Still no `--reuse-values`.
