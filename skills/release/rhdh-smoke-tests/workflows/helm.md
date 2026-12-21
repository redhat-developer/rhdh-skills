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
`global.clusterRouterBase` + `assets/helm-values-guest-1.y.yaml`, 2.x
`openshift.clusterRouterBase` + `assets/helm-values-guest-2.y.yaml`. Both layouts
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
oc -n "${NS}" get sts redhat-developer-hub-postgresql -o jsonpath='{.metadata.generation}/{.status.observedGeneration} {.status.updateRevision}{"\n"}'
oc -n "${NS}" get rs -o custom-columns='REV:.metadata.annotations.deployment\.kubernetes\.io/revision,NAME:.metadata.name,DESIRED:.spec.replicas'
oc -n "${NS}" get pods -o custom-columns='NAME:.metadata.name,RESTARTS:.status.containerStatuses[*].restartCount,CREATED:.metadata.creationTimestamp'
helm -n "${NS}" history redhat-developer-hub
```

Expected: Deployment generation +1 per `helm` command, and `helm history` shows
one revision per step. On `oci://quay.io/rhdh/chart` installs `helm history`
names the chart `chart-<tag>` — the OCI artifact's chart name is `chart`; that is
expected. The PostgreSQL StatefulSet may roll whenever the chart changes its pod
template (image or annotations), not only on an image bump:
`2.1.0` → `2.1-258-CI` rolled it with an identical `postgresql-18` digest. A
superseded ReplicaSet legitimately stays at desired 0, and a replaced pod resets
`restartCount`, so compare it against `creationTimestamp`.

## Layout

Probe the target chart. Both modes use the same command, and it must fail
loudly: an unreadable chart must not fall back to 1x.

```bash
SHOW_ERR=$(mktemp)
if ! VALUES=$(helm show values "${CHART_REF}" --version "${TARGET_CHART}" 2>"${SHOW_ERR}"); then
  echo "cannot read values for ${CHART_REF} ${TARGET_CHART}" >&2
  cat "${SHOW_ERR}" >&2
  exit 1
fi
if grep -qE '^openshift:' <<< "${VALUES}"; then LAYOUT=2x; else LAYOUT=1x; fi
grep '^Digest:' "${SHOW_ERR}" || true   # MODE=rc only: Helm 4 prints it for OCI refs
echo "layout ${LAYOUT} stream ${STREAM} ROUTER_KEY=${ROUTER_KEY} GUEST_VALUES=${GUEST_VALUES}"
```

Keep stderr: `2>/dev/null` would discard the `Pulled:`/`Digest:` lines Helm 4 prints
on stderr. Those lines exist in `MODE=rc` only, because `CHART_REF` is `oci://...`;
there, record the digest — it is the chart actually read. `MODE=ga` pulls the chart
from the `openshift-helm-charts` repo: stderr is empty, there is no digest line, and
nothing is recorded. `--version "${TARGET_CHART}"` already pins that chart.

The probe result must match the stream major (`1x` for `1.x`, `2x` for `2.x`);
otherwise stop. A mismatch means the chart and the values disagree and the Route
falls back to `apps.example.com`.

Both layouts ship the same shape: a PostgreSQL StatefulSet
(`redhat-developer-hub-postgresql`) with a data PVC
(`data-redhat-developer-hub-postgresql-0`), and a 2/2 hub (`backstage-backend` +
`lightspeed-core`) with a `<pod>-dynamic-plugins-root` PVC. Init containers
differ per major: 1.x runs `install-dynamic-plugins` + `lightspeed-rag-init`;
2.x runs `install-dynamic-plugins` + `wait-for-db` (no rag-init in the 2.x
chart). 2.x moves the database image to `rhel10/postgresql-18`; 1.x uses
`rhel9/postgresql-15`. Both need `registry.redhat.io` pull access and a default
StorageClass.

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

First GA of a stream: there is no step 2 upgrade — step 1 is the fresh
`helm install` of the target (see step 1).

```bash
helm upgrade redhat-developer-hub "${CHART_REF}" --version "${TARGET_CHART}" \
  -n "${NS}" \
  -f "${GUEST_VALUES}" \
  --set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"
oc -n "${NS}" rollout status deploy/redhat-developer-hub --timeout=15m
oc -n "${NS}" rollout status statefulset/redhat-developer-hub-postgresql --timeout=15m
```

Assert the target images before verify. In `MODE=rc` the `backstage-backend`
image must end in `@${HUB_DIGEST}` and the `install-dynamic-plugins`
initContainer `CATALOG_INDEX_IMAGE` env in `@${INDEX_DIGEST}`, or in an amd64
child of either. The CI chart pins both by digest, so a mismatch is `❌ fail`
for the target row (another build was installed), not something to explain
away. `MODE=ga` checks registries instead (below).

Do not compare the chart tag against the announced
`quay.io/rhdh/chart@sha256:…` digest: that artifact is the CI run's chart build
image index, not a Helm chart (`helm show chart` on it fails with
`could not load config with mediatype application/vnd.cncf.helm.config.v1+json`),
so it never equals the `x.y-N-CI` tag's chart digest. These two image assertions
— hub and `CATALOG_INDEX_IMAGE`, read from the chart defaults — are what prove
the RC build was installed.

```bash
HUB_IMAGE=$(oc -n "${NS}" get deploy redhat-developer-hub -o json \
  | jq -r '.spec.template.spec.containers[] | select(.name == "backstage-backend") | .image')
INDEX_IMAGE=$(oc -n "${NS}" get deploy redhat-developer-hub -o json \
  | jq -r '.spec.template.spec.initContainers[] | select(.name == "install-dynamic-plugins")
           | .env[]? | select(.name == "CATALOG_INDEX_IMAGE") | .value')
echo "hub ${HUB_IMAGE}"; echo "index ${INDEX_IMAGE}"
if [ "${MODE}" = rc ]; then
  # an announced manifest list, or one of its children, both count as a match
  digests() { skopeo inspect --raw "docker://${1%@*}@${2}" | jq -r --arg d "${2}" '[$d] + [.manifests[]?.digest] | .[]'; }
  digests "${HUB_IMAGE}" "${HUB_DIGEST}" | grep -qx "${HUB_IMAGE##*@}" \
    || echo "FAIL hub ${HUB_IMAGE##*@} ≠ announced ${HUB_DIGEST}"
  digests "${INDEX_IMAGE}" "${INDEX_DIGEST}" | grep -qx "${INDEX_IMAGE##*@}" \
    || echo "FAIL index ${INDEX_IMAGE##*@} ≠ announced ${INDEX_DIGEST}"
fi
```

A `FAIL` line makes the target row `❌ fail` with that reason. The image ref
must be digest-pinned (`…@sha256:`); a tag-only ref is a failure as well.

`MODE=rc` may show Quay `*-CI` images. `MODE=ga` must show the published
`registry.redhat.io/rhdh/…` hub, and the catalog index stays on
`registry.access.redhat.com/rhdh/plugin-catalog-index@sha256:…`. On 2.x the
`postgresql-18` and `lightspeed-stack-rhel9` images are expected on every step.

Then verify, with the restart evidence (above). Live:
`Helm: deployed target ${TARGET_VER} (RC ${TARGET_CHART}, hub sha256:<first 8>)`,
e.g. `(RC 2.1-258-CI, hub sha256:65985a07)`, or
`Helm: deployed target ${TARGET_VER} (GA)`.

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
