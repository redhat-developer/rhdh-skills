# Helm smoke chain

Default chain: one namespace, one release `redhat-developer-hub`, three steps:
previous GA → target → higher-stream GA. Each step is **one** `helm` command
carrying all config — chart version, Guest `-f "${GUEST_VALUES}"`, and
`--set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"`. That is what a customer does
with their values file, and it gives one rollout per step. Never
`--reuse-values`: that pins the GA hub / catalog-index / lightspeed digests
over the target chart.

A second rollout or restart after a step is a finding: the step did not carry
its own config. Report it, do not paper over it with a re-run.

The same chain runs for a published target (GA) and a candidate (RC). `MODE` is
the only thing that selects between them:

- `MODE=rc`: `TARGET_CHART` is the Quay CI chart tag **with** `-CI`
  (`X.Y-N-CI`, e.g. `2.1-258-CI`; `2.1-258` does not exist), `CHART_REF` is
  `oci://quay.io/rhdh/chart`.
- `MODE=ga`: `TARGET_CHART` equals `TARGET_VER` (the published chart version is
  the RHDH version), `CHART_REF` is
  `openshift-helm-charts/redhat-developer-hub`.

`${CLUSTER_ROUTER_BASE}` is the live ingress domain (not `apps.example.com`).
Parent derived it before launching this agent. The chart layout for this stream
gives `${ROUTER_KEY}` and `${GUEST_VALUES}` (SKILL.md "Shared setup"): 1.y
`global.clusterRouterBase` + `assets/helm-values-guest-1.y.yaml`, 2.y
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
one revision per step. On the first-GA path step 1 is skipped and step 2's
`helm upgrade --install` is the only command: Deployment generation `1` and one
Helm revision. On `oci://quay.io/rhdh/chart` installs `helm history` names the
chart `chart-<tag>` — the OCI artifact's chart name is `chart`; that is expected.
The PostgreSQL StatefulSet may roll whenever the chart changes its pod template
(image or annotations), not only on an image bump:
`2.1.0` → `2.1-258-CI` rolled it with an identical `postgresql-18` digest. A
superseded ReplicaSet legitimately stays at desired 0, and a replaced pod resets
`restartCount`, so compare it against `creationTimestamp`.

## Layout

Probe the target chart. Both modes use the same command, and it must fail
loudly: an unreadable chart must not fall back to 1.y.

```bash
SHOW_ERR=$(mktemp)
if ! VALUES=$(helm show values "${CHART_REF}" --version "${TARGET_CHART}" 2>"${SHOW_ERR}"); then
  echo "cannot read values for ${CHART_REF} ${TARGET_CHART}" >&2
  cat "${SHOW_ERR}" >&2
  exit 1
fi
if grep -qE '^openshift:' <<< "${VALUES}"; then LAYOUT=2.y; else LAYOUT=1.y; fi
grep '^Digest:' "${SHOW_ERR}" || true   # MODE=rc only: Helm 4 prints it for OCI refs
echo "layout ${LAYOUT} stream ${STREAM} ROUTER_KEY=${ROUTER_KEY} GUEST_VALUES=${GUEST_VALUES}"
```

Keep stderr: `2>/dev/null` would discard the `Pulled:`/`Digest:` lines Helm 4 prints
on stderr. Those lines exist in `MODE=rc` only, because `CHART_REF` is `oci://...`;
there, record the digest — it is the chart actually read. `MODE=ga` pulls the chart
from the `openshift-helm-charts` repo: stderr is empty, there is no digest line, and
nothing is recorded. `--version "${TARGET_CHART}"` already pins that chart.

The probe result must match the stream major (`1.y` or `2.y`);
otherwise stop. A mismatch means the chart and the values disagree and the Route
falls back to `apps.example.com`.

Both layouts ship the same shape: a PostgreSQL StatefulSet
(`redhat-developer-hub-postgresql`) with a data PVC
(`data-redhat-developer-hub-postgresql-0`), and a 2/2 hub (`backstage-backend` +
`lightspeed-core`) with a `<pod>-dynamic-plugins-root` PVC. Init containers
differ per major: 1.y runs `install-dynamic-plugins` + `lightspeed-rag-init`;
2.y runs `install-dynamic-plugins` + `wait-for-db` (no rag-init in the 2.y
chart). 2.y defaults the database image to `rhel10/postgresql-18`; 1.y uses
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

`${PREV_GA}` must share this stream's major in the default chain. To start from
a 1.y previous-major GA, use the cross-major chain below, which passes the 1.y
values explicitly.

First GA of a stream (`x.y.0`, e.g. `2.1.0`): there is no in-stream previous GA.
Skip this step (`⚠️ skip (first GA of the stream)`); step 2's
`helm upgrade --install` creates the release from the target chart.

Then verify, with the restart evidence (above).
Live: `Helm: deployed previous GA ${PREV_GA}`.

### 2. Upgrade to the target

```bash
helm upgrade --install redhat-developer-hub "${CHART_REF}" \
  --version "${TARGET_CHART}" -n "${NS}" --create-namespace \
  -f "${GUEST_VALUES}" \
  --set "${ROUTER_KEY}=${CLUSTER_ROUTER_BASE}"
oc -n "${NS}" rollout status deploy/redhat-developer-hub --timeout=15m
oc -n "${NS}" rollout status statefulset/redhat-developer-hub-postgresql --timeout=15m
```

`--install` creates the release on the first-GA path; step 1 is skipped, not run
as a separate install.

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
so it never equals the `X.Y-N-CI` tag's chart digest. These two image assertions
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
`registry.access.redhat.com/rhdh/plugin-catalog-index@sha256:…`. On default-chain
2.y steps the `postgresql-18` and `lightspeed-stack-rhel9` images are expected.

Then verify, with the restart evidence (above). Live:
`Helm: deployed target ${TARGET_VER} (RC ${TARGET_CHART}, hub sha256:<first 8>)`,
e.g. `(RC 2.1-258-CI, hub sha256:65985a07)`, or
`Helm: deployed target ${TARGET_VER} (GA)`.

### 3. Higher-stream (older branch only)

Skip when the target is already the newest stream. The default chain does not
cross a major (`1.y` → `2.y`); the opt-in cross-major chain below does, keeping
PostgreSQL 15. Otherwise target the latest **published** GA of
`${NEXT_STREAM}` (`${NEXT_GA}`), not a CI tag. Live skip:
`Helm: skipped higher-stream (this stream is newest)` or
`Helm: skipped higher-stream (1.y → 2.y not exercised)`.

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

## Cross-major chain (opt-in, `XMAJOR=1`)

Run only when `XMAJOR=1` and the target is 2.y. It may share the main cluster.
Use `${NS_XM_HELM}` and release `redhat-developer-hub` for both steps; never run
this chain in `${NS_HELM}`. The target is `${TARGET_VER}` from `${CHART_REF}` /
`${TARGET_CHART}`, RC or GA per `MODE`. Append this chain's two rows after the
seven default rows.

The 2.1 chart defaults to `rhel10/postgresql-18`; a PostgreSQL 15 data directory
does not start on 18. Keep the 1.y `rhel9/postgresql-15` image and digest rather
than migrating or deleting the PVC, as the RHDH 2.1 migration docs support. The
PG15 → 18 migration is covered by rhdh CI `upgrade.sh` + `lib/postgres.sh`.

### X1. Install previous-major GA

```bash
helm upgrade --install redhat-developer-hub openshift-helm-charts/redhat-developer-hub \
  --version "${XM_FROM}" -n "${NS_XM_HELM}" --create-namespace \
  -f "${SKILL_DIR}/assets/helm-values-guest-1.y.yaml" \
  --set "global.clusterRouterBase=${CLUSTER_ROUTER_BASE}"
oc -n "${NS_XM_HELM}" rollout status deploy/redhat-developer-hub --timeout=15m
oc -n "${NS_XM_HELM}" rollout status statefulset/redhat-developer-hub-postgresql --timeout=15m
python3 "${SKILL_DIR}/scripts/verify_ns.py" --namespace "${NS_XM_HELM}"
```

Run the restart-evidence block above with `NS="${NS_XM_HELM}"`.
Live: `Helm: deployed previous-major GA ${XM_FROM}`.
Row: `Install Helm previous-major GA ${XM_FROM}`.

### X2. Upgrade to the target

Record the PostgreSQL 15 image and data PVC first:

```bash
PG15_IMAGE=$(oc -n "${NS_XM_HELM}" get sts redhat-developer-hub-postgresql \
  -o jsonpath='{.spec.template.spec.containers[0].image}')
case "${PG15_IMAGE}" in
  */rhel9/postgresql-15@sha256:*) ;;
  *) echo "FAIL expected digest-pinned rhel9/postgresql-15, got ${PG15_IMAGE}"; exit 1 ;;
esac
PG15_REGISTRY=${PG15_IMAGE%%/*}
PG15_DIGEST=${PG15_IMAGE##*@}
PVC_UID=$(oc -n "${NS_XM_HELM}" get pvc data-redhat-developer-hub-postgresql-0 \
  -o jsonpath='{.metadata.uid}')
[ -n "${PVC_UID}" ] \
  || { echo "FAIL data-redhat-developer-hub-postgresql-0 has no PVC UID"; exit 1; }
echo "PG15_IMAGE=${PG15_IMAGE} PG15_REGISTRY=${PG15_REGISTRY} PG15_DIGEST=${PG15_DIGEST} PVC_UID=${PVC_UID}"
```

The 2.y values file is the customer's values migration: the 2.y chart silently
ignores the 1.y `global.*` / `upstream.*` keys. Never use `--reuse-values`.

```bash
helm upgrade redhat-developer-hub "${CHART_REF}" \
  --version "${TARGET_CHART}" -n "${NS_XM_HELM}" \
  -f "${SKILL_DIR}/assets/helm-values-guest-2.y.yaml" \
  --set "openshift.clusterRouterBase=${CLUSTER_ROUTER_BASE}" \
  --set "postgresql.image.registry=${PG15_REGISTRY}" \
  --set postgresql.image.repository=rhel9/postgresql-15 \
  --set "postgresql.image.digest=${PG15_DIGEST}"
oc -n "${NS_XM_HELM}" rollout status deploy/redhat-developer-hub --timeout=15m
oc -n "${NS_XM_HELM}" rollout status statefulset/redhat-developer-hub-postgresql --timeout=15m
```

Assert the retained database, printing `FAIL` lines as in step 2:

```bash
PG15_IMAGE_AFTER=$(oc -n "${NS_XM_HELM}" get sts redhat-developer-hub-postgresql \
  -o jsonpath='{.spec.template.spec.containers[0].image}')
PVC_UID_AFTER=$(oc -n "${NS_XM_HELM}" get pvc data-redhat-developer-hub-postgresql-0 \
  -o jsonpath='{.metadata.uid}')
SERVER_VERSION=$(oc -n "${NS_XM_HELM}" exec redhat-developer-hub-postgresql-0 -- \
  psql -X -U postgres -tAc 'SHOW server_version')
echo "image ${PG15_IMAGE_AFTER}; PVC ${PVC_UID_AFTER}; server_version ${SERVER_VERSION}"
case "${PG15_IMAGE_AFTER}" in
  *postgresql-15*@${PG15_DIGEST}) ;;
  *) echo "FAIL PostgreSQL image ${PG15_IMAGE_AFTER} does not keep postgresql-15@${PG15_DIGEST}" ;;
esac
[ "${PVC_UID_AFTER}" = "${PVC_UID}" ] \
  || echo "FAIL PostgreSQL PVC UID changed: ${PVC_UID} -> ${PVC_UID_AFTER}"
case "${SERVER_VERSION}" in
  15.*) ;;
  *) echo "FAIL PostgreSQL server_version ${SERVER_VERSION}, expected 15.x" ;;
esac
DB_STATUS=$(oc -n "${NS_XM_HELM}" get pod redhat-developer-hub-postgresql-0 -o json \
  | jq -c '[.status.initContainerStatuses[]?, .status.containerStatuses[]?
           | {name: .name, restarts: .restartCount,
              state: (.state | keys[0]), reason: .state.waiting.reason}]')
echo "PostgreSQL containers ${DB_STATUS}"
jq -e 'all(.[]; .reason != "CrashLoopBackOff")' <<< "${DB_STATUS}" >/dev/null \
  || echo "FAIL PostgreSQL pod CrashLoopBackOff: ${DB_STATUS}"
```

The PVC UID must be unchanged, `SHOW server_version` must start with `15.`, and
the DB pod must not be `CrashLoopBackOff`; `verify_ns.py` also fails on bad pod
states. The packages count right after X2 is the 1.y index's (the retained
database still serves it until the hourly `extensions-package-provider`
refresh; SKILL.md Gotchas) — not a failure and not comparable with a fresh 2.y
install's count. In `MODE=rc`, run the step 2 assertion block with
`NS="${NS_XM_HELM}"` for the hub and `CATALOG_INDEX_IMAGE` digests. Any `FAIL`
makes the X2 row `❌ fail`.

```bash
python3 "${SKILL_DIR}/scripts/verify_ns.py" --namespace "${NS_XM_HELM}"
```

Run the restart-evidence block above with `NS="${NS_XM_HELM}"`.
Live: `Helm: deployed cross-major ${XM_FROM} → ${TARGET_VER} (RC ${TARGET_CHART}, hub sha256:<first 8>; PostgreSQL 15 kept)`,
or `Helm: deployed cross-major ${XM_FROM} → ${TARGET_VER} (GA; PostgreSQL 15 kept)`.
Row: `Upgrade Helm cross-major ${XM_FROM} → ${TARGET_VER} (RC ${TARGET_CHART}, hub sha256:<first 8>; PostgreSQL 15 kept)`,
or the same row with `(GA; PostgreSQL 15 kept)`.

X2 rolls the hub Deployment once and the PostgreSQL StatefulSet once because the
2.y chart changes the pod template; both are expected, not findings. A DB pod
crash loop is the finding the pin is there to prevent.
