# Helm smoke chain

One namespace, one release `redhat-developer-hub`. Each step is **one**
`helm` command: this chart version, Guest `-f "${GUEST_VALUES}"`, and
`--set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"`. Do not pass
`--reuse-values` — that pins GA hub / catalog-index / lightspeed digests over
the RC chart and forces a second upgrade. Then wait for rollout and verify.

`${CLUSTER_ROUTER_BASE}` is the live ingress domain (not `apps.example.com`).
Parent derived it before launching this agent. `${ROUTER_KEY}` and
`${GUEST_VALUES}` are the chart layout for this stream (SKILL.md "Shared setup"):
1.x `global.clusterRouterBase` + `assets/helm-values-guest.yaml`, 2.x
`openshift.clusterRouterBase` + `assets/helm-values-guest-2x.yaml`. Both layouts
are published as `redhat-developer-hub`; only the values differ.

```bash
helm repo add openshift-helm-charts https://charts.openshift.io/
helm repo update
NS="${NS_HELM}"
```

Resolve `${PREV_GA}` / `${NEXT_GA}` after this update, not before: a stale local
index reports an older GA as newest.

Before the first install, confirm the chart layout. Fail loudly: an unreadable
chart must not fall back to 1x.

```bash
if ! VALUES=$(helm show values oci://quay.io/rhdh/chart \
      --version "${RC_CHART}" 2>/dev/null); then
  echo "cannot read values for ${RC_CHART}" >&2
  exit 1
fi
if grep -qE '^openshift:' <<< "${VALUES}"; then LAYOUT=2x; else LAYOUT=1x; fi
echo "layout ${LAYOUT} stream ${STREAM} ROUTER_KEY=${ROUTER_KEY} GUEST_VALUES=${GUEST_VALUES}"
```

GA run: `helm show values openshift-helm-charts/redhat-developer-hub --version "${RC_VER}"`
— the published chart version equals the RHDH version. The probe result must
still match the stream major (`1x` for `1.x`, `2x` for `2.x`); otherwise stop.
A mismatch means the chart and the values disagree and the Route falls back to
`apps.example.com`.

2.x also deploys a PostgreSQL StatefulSet with a PVC and a `lightspeed-core`
container (`intelligentAssistant.enabled: true` by default). The hub pod is 2/2,
so it needs `registry.redhat.io` pull access and a default StorageClass.

Fail the chain if an upgrade rolls back, CrashLoops, or Guest/catalog breaks.

After each verify, print a live line (`Helm: deployed …` or `FAILED`).

## RC (default)

### 1. Install previous GA

```bash
helm install redhat-developer-hub openshift-helm-charts/redhat-developer-hub \
  --version "${PREV_GA}" --namespace "${NS}" --create-namespace \
  -f "${GUEST_VALUES}" \
  --set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"
oc -n "${NS}" rollout status deploy/redhat-developer-hub --timeout=15m
```

`${PREV_GA}` must share this stream's major. A previous GA from another major
uses the other layout — stop and ask, do not reuse these values.

2.x also waits for the PostgreSQL StatefulSet:
`oc -n "${NS}" rollout status statefulset/redhat-developer-hub-postgresql --timeout=15m`.

Then verify. Live: `Helm: deployed older version ${PREV_GA}`.

### 2. Upgrade to this RC

```bash
helm upgrade redhat-developer-hub oci://quay.io/rhdh/chart --version "${RC_CHART}" \
  -n "${NS}" \
  -f "${GUEST_VALUES}" \
  --set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"
oc -n "${NS}" rollout status deploy/redhat-developer-hub --timeout=15m
```

2.x additionally waits for
`oc -n "${NS}" rollout status statefulset/redhat-developer-hub-postgresql --timeout=15m`
(the RC upgrade rolls PostgreSQL too).

Assert the RC images before verify: the `backstage-backend` image and the
`install-dynamic-plugins` initContainer `CATALOG_INDEX_IMAGE` env must equal the
announced hub and index digests (or their amd64 child digests).

```bash
oc -n "${NS}" get deploy redhat-developer-hub -o json \
  | jq -r '.spec.template.spec.containers[] | select(.name == "backstage-backend") | .image'
oc -n "${NS}" get deploy redhat-developer-hub -o json \
  | jq -r '.spec.template.spec.initContainers[] | select(.name == "install-dynamic-plugins")
           | .env[]? | select(.name == "CATALOG_INDEX_IMAGE") | .value'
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
oc -n "${NS}" rollout status deploy/redhat-developer-hub --timeout=15m
```

Then verify. The hub must be the GA digest (`SKILL.md` gotcha: the catalog index
stays on `registry.access.redhat.com`). Live:
`Helm: deployed higher-stream GA ${NEXT_GA}`.

## GA run (only if asked)

Same three steps in `${NS_HELM}`. Step 2 uses `--version "${RC_VER}"` from
`openshift-helm-charts/redhat-developer-hub` instead of `oci://quay.io/rhdh/chart`.
The hub image must be `registry.redhat.io/rhdh/…`; the catalog index stays
`registry.access.redhat.com/rhdh/plugin-catalog-index@sha256:…`. The 2.x extras
(`postgresql-18`, `lightspeed-stack-rhel9`) are expected on every step. Still no
`--reuse-values`.
