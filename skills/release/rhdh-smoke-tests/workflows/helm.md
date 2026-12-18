# Helm smoke chain

One namespace, one release `redhat-developer-hub`, three steps: previous GA →
target → higher-stream GA. Each step is **one** `helm` command carrying all
config — chart version, Guest `-f "${GUEST_VALUES}"`, and
`--set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"`. That is what a customer does
with their values file, and it gives one rollout per step. Never
`--reuse-values`: that pins the GA hub / catalog-index / lightspeed digests
over the target chart.

A second rollout or restart after a step is a finding: the step did not carry
its own config. Report it, do not paper over it with a re-run.

The same chain runs for a published target (GA) and a candidate (RC). `MODE` is
the only thing that selects between them:

- `MODE=rc`: `TARGET_CHART` is the Quay CI chart tag **with** `-CI`
  (`x.y-N-CI`, e.g. `2.1-258-CI`; `2.1-258` does not exist), `CHART_REF` is
  `oci://quay.io/rhdh/chart`.
- `MODE=ga`: `TARGET_CHART` equals `TARGET_VER` (the published chart version is
  the RHDH version), `CHART_REF` is
  `openshift-helm-charts/redhat-developer-hub`.

`${CLUSTER_ROUTER_BASE}` is the live ingress domain (not `apps.example.com`).
Parent derived it before launching this agent. The chart layout for this stream
gives `${ROUTER_KEY}` and `${GUEST_VALUES}` (SKILL.md "Shared setup"): 1.x
`global.clusterRouterBase` + `assets/helm-values-guest-1x.yaml`, 2.x
`openshift.clusterRouterBase` + `assets/helm-values-guest-2x.yaml`. Both layouts
are published as `redhat-developer-hub`; only the values differ.

```bash
helm repo add openshift-helm-charts https://charts.openshift.io/
helm repo update
NS="${NS_HELM}"
```

`${PREV_GA}` / `${NEXT_GA}` normally come from the parent. Re-check them after
this update: a stale local index reports an older GA as newest. If the refreshed
index disagrees with the parent, stop and ask.

## Restart evidence

Record after each step's rollout:

```bash
oc -n "${NS}" get deploy redhat-developer-hub -o jsonpath='{.metadata.generation}{"\n"}'
oc -n "${NS}" get rs -o custom-columns='REV:.metadata.annotations.deployment\.kubernetes\.io/revision,NAME:.metadata.name,DESIRED:.spec.replicas'
oc -n "${NS}" get pods -o custom-columns='NAME:.metadata.name,RESTARTS:.status.containerStatuses[*].restartCount,CREATED:.metadata.creationTimestamp'
helm -n "${NS}" history redhat-developer-hub
```

Expected: Deployment generation +1 per `helm` command, and `helm history` shows
one revision per step. The PostgreSQL StatefulSet may roll too when the chart
bumps its image. A superseded ReplicaSet legitimately stays at desired 0, and a
replaced pod resets `restartCount`, so compare it against `creationTimestamp`.

## Layout

Probe the target chart. Both modes use the same command, and it must fail
loudly: an unreadable chart must not fall back to 1x.

```bash
if ! VALUES=$(helm show values "${CHART_REF}" --version "${TARGET_CHART}" 2>/dev/null); then
  echo "cannot read values for ${CHART_REF} ${TARGET_CHART}" >&2
  exit 1
fi
if grep -qE '^openshift:' <<< "${VALUES}"; then LAYOUT=2x; else LAYOUT=1x; fi
echo "layout ${LAYOUT} stream ${STREAM} ROUTER_KEY=${ROUTER_KEY} GUEST_VALUES=${GUEST_VALUES}"
```

The probe result must match the stream major (`1x` for `1.x`, `2x` for `2.x`);
otherwise stop. A mismatch means the chart and the values disagree and the Route
falls back to `apps.example.com`.

Both layouts ship the same shape: a PostgreSQL StatefulSet
(`redhat-developer-hub-postgresql`) with a PVC, and a 2/2 hub
(`backstage-backend` + `lightspeed-core`) with `install-dynamic-plugins` and
`lightspeed-rag-init` init containers. 2.x only moves the database image to
`rhel10/postgresql-18`; 1.x uses `rhel9/postgresql-15`. Both need
`registry.redhat.io` pull access and a default StorageClass.

Fail the chain if an upgrade rolls back, CrashLoops, or Guest/catalog breaks.
Equal `Total items` across a z-stream upgrade is expected; a drop is the finding.

After each verify, print a live line (`Helm: deployed …` or `FAILED`).

### 1. Install previous GA

```bash
helm install redhat-developer-hub openshift-helm-charts/redhat-developer-hub \
  --version "${PREV_GA}" --namespace "${NS}" --create-namespace \
  -f "${GUEST_VALUES}" \
  --set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"
oc -n "${NS}" rollout status deploy/redhat-developer-hub --timeout=15m
oc -n "${NS}" rollout status statefulset/redhat-developer-hub-postgresql --timeout=15m
```

`${PREV_GA}` must share this stream's major. A previous GA from another major
uses the other layout — stop and ask, do not reuse these values.

First GA of a stream (`x.y.0`, e.g. `2.1.0`): there is no in-stream previous GA.
Skip this step (`⚠️ skip (first GA of the stream)`) and run step 2 as a fresh
`helm install` of the target chart instead of a `helm upgrade`.

Then verify, with the restart evidence (above).
Live: `Helm: deployed previous GA ${PREV_GA}`.

### 2. Upgrade to the target

```bash
helm upgrade redhat-developer-hub "${CHART_REF}" --version "${TARGET_CHART}" \
  -n "${NS}" \
  -f "${GUEST_VALUES}" \
  --set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"
oc -n "${NS}" rollout status deploy/redhat-developer-hub --timeout=15m
oc -n "${NS}" rollout status statefulset/redhat-developer-hub-postgresql --timeout=15m
```

Assert the target images before verify, in either mode: the `backstage-backend`
image and the `install-dynamic-plugins` initContainer `CATALOG_INDEX_IMAGE` env
must equal the announced hub and index digests (or their amd64 child digests).

```bash
oc -n "${NS}" get deploy redhat-developer-hub -o json \
  | jq -r '.spec.template.spec.containers[] | select(.name == "backstage-backend") | .image'
oc -n "${NS}" get deploy redhat-developer-hub -o json \
  | jq -r '.spec.template.spec.initContainers[] | select(.name == "install-dynamic-plugins")
           | .env[]? | select(.name == "CATALOG_INDEX_IMAGE") | .value'
```

`MODE=rc` may show Quay `*-CI` images. `MODE=ga` must show the published
`registry.redhat.io/rhdh/…` hub, and the catalog index stays on
`registry.access.redhat.com/rhdh/plugin-catalog-index@sha256:…`. On 2.x the
`postgresql-18` and `lightspeed-stack-rhel9` images are expected on every step.

Then verify, with the restart evidence (above). Live:
`Helm: deployed target ${TARGET_VER} (RC ${TARGET_CHART})`, e.g.
`(RC 1.10-253-CI)`, or `Helm: deployed target ${TARGET_VER} (GA)`.

### 3. Higher-stream (older branch only)

Skip when the target is already the newest stream. Skip when the next stream
crosses a major (`1.x` → `2.x`): the 2.x chart needs migrated values and its
PostgreSQL 18 default breaks an in-place upgrade. Target the latest
**published** GA of `${NEXT_STREAM}` (`${NEXT_GA}`), not a CI tag. Live skip:
`Helm: skipped higher-stream (this stream is newest)` or
`Helm: skipped higher-stream (1.x → 2.x not exercised)`.

This step always uses the published repo, never `${CHART_REF}`: a higher stream
is always a published GA, even in RC mode.

```bash
helm upgrade redhat-developer-hub openshift-helm-charts/redhat-developer-hub \
  --version "${NEXT_GA}" -n "${NS}" \
  -f "${GUEST_VALUES}" \
  --set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"
oc -n "${NS}" rollout status deploy/redhat-developer-hub --timeout=15m
oc -n "${NS}" rollout status statefulset/redhat-developer-hub-postgresql --timeout=15m
```

Then verify, with the restart evidence (above). The hub must be the GA digest
(`SKILL.md` gotcha: the catalog index stays on `registry.access.redhat.com`).
Live: `Helm: deployed higher-stream GA ${NEXT_GA}`.
