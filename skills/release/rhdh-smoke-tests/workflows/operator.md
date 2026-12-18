# Operator smoke chain

One Backstage CR namespace (`${NS_OP}`). The OLM Subscription is cluster-wide in
`rhdh-operator`. Fail if CSV `replaces` cannot resolve or an InstallPlan is
`Failed`. After each verify, print a live line (`Operator: deployed …` or
`FAILED`).

The whole chain runs with `installPlanApproval: Manual`, the way a customer
approves a pending upgrade: OLM resolves the same path and nothing installs until
`operator_upgrade.py --target-csv` approves a plan that installs that CSV. Never
leave a Subscription on `Automatic` — once the target is published, OLM jumps
past the version the step is meant to verify and the step proves nothing.

`MODE` (`rc`|`ga`) differs only in whether the RC catalog installer runs;
everything else is one chain. In GA mode the hub image must be
`registry.redhat.io/rhdh/…` and the catalog index stays
`registry.access.redhat.com`. The Subscription channel is `fast-${STREAM}`: 1.x
publishes `fast` and `fast-1.y` (same content), 2.x publishes `fast-2.y` only —
there is no bare `fast` on 2.x.

One cluster per stream: the operator is AllNamespaces and copies its CSV into
every namespace, so a leftover Subscription/CSV/CatalogSource from another stream
breaks both chains. Remove the other stream's operator first. Never make `rhdh`
(the IIB namespace that CatalogSources point at) a chain namespace.

Catalog source for an RC CSV:
[install-rhdh-catalog-source.sh](https://github.com/redhat-developer/rhdh-operator/blob/release-1.10/.rhdh/scripts/install-rhdh-catalog-source.sh)
— always download from `refs/heads/release-${STREAM}`, never `main` (`main`
rejects `-v` below 2.2).

CSV upgrades (channel / `startingCSV` / `source` / InstallPlan) go through
`scripts/operator_upgrade.py`. Do not hand-roll `oc patch` for those. Its
`patched (no change)` line is normal when the channel is already set.

```bash
NS="${NS_OP}"
SUB_NS=rhdh-operator
CR=redhat-developer-hub
PREV_CSV=rhdh-operator.v${PREV_GA}
TARGET_CSV=rhdh-operator.v${TARGET_VER}
NEXT_GA_CSV=${NEXT_GA:+rhdh-operator.v${NEXT_GA}}
```

## Guest (ConfigMap + CR)

Apply this only after the operator CSV is `Succeeded` — step 1 normally, step 2
in the first-GA path: the Backstage CRD arrives with that CSV, so an earlier CR
apply fails on an unknown kind.

Guest is off by default and must exist when the CR is created. Create the
ConfigMap first, then the CR with it referenced — patching a CR whose first pod
is starting races two backends on DB migrations
(`relation "knex_migrations_lock" does not exist`).

```bash
oc apply -f - <<EOF
apiVersion: v1
kind: Namespace
metadata:
  name: ${NS}
EOF
oc -n "${NS}" create configmap app-config-guest \
  --from-file=app-config-guest.yaml="${SKILL_DIR}/assets/app-config-guest.yaml" \
  --dry-run=client -o yaml | oc apply -f -
# 2.x registers Guest as a dynamic plugin; the 1.x CRD has no such field
PLUGINS=
if [ "${TARGET_VER%%.*}" -ge 2 ]; then
  PLUGINS='    dynamicPlugins:
      - enabled: true
        package: ref://backstage-plugin-auth-backend-module-guest-provider'
fi
oc apply -n "${NS}" -f - <<EOF
apiVersion: rhdh.redhat.com/v1alpha5
kind: Backstage
metadata:
  name: ${CR}
spec:
  application:
    appConfig:
      configMaps:
        - name: app-config-guest
${PLUGINS}
EOF
oc -n "${NS}" wait --for=create "deploy/backstage-${CR}" --timeout=5m
```

`v1alpha5` is served on 1.9+ and is required for inline `dynamicPlugins`; use
`v1alpha4` only on 1.8. 1.x omits `dynamicPlugins` — Guest is built in, and the
CRD prunes the field. On 2.x auth providers are dynamic plugins, so the block
sets it: app-config alone registers none.

The operator creates the Deployment asynchronously, so `wait --for=create` must
come before any `rollout status`, which is otherwise `NotFound`.

The chain creates the CR once. Avoid patching it afterwards: a CR patch updates
the operator-generated `backstage-dynamic-plugins-<cr>` ConfigMap, but the pod
template's `rhdh.redhat.com/ext-config-hash` covers only watched external
objects, so the Deployment does not roll and the plugin never installs. If a CR
patch is unavoidable, roll it yourself:
`oc -n "${NS}" rollout restart deploy/backstage-${CR}` and wait for it.

## Restart evidence

Record after each step's rollout. Expected here: Deployment generation 1 at
create, +1 for the step 2 operator re-roll, nothing else (a higher-stream
operator re-rolls it once more).

```bash
oc -n "${NS}" get deploy "backstage-${CR}" -o jsonpath='{.metadata.generation}{"\n"}'
oc -n "${NS}" get rs -o custom-columns='REV:.metadata.annotations.deployment\.kubernetes\.io/revision,NAME:.metadata.name,DESIRED:.spec.replicas'
oc -n "${NS}" get pods -o custom-columns='NAME:.metadata.name,RESTARTS:.status.containerStatuses[*].restartCount,CREATED:.metadata.creationTimestamp'
```

A superseded ReplicaSet legitimately stays at desired 0. A replaced pod resets
`restartCount`, so compare it against the pod `creationTimestamp`, not the
previous count.

## 1. Install previous GA

The OperatorGroup must be named exactly `rhdh-operator-group` (all-namespaces);
the installer aborts with "Only one OperatorGroup is allowed per namespace …
'rhdh-operator-group'" otherwise. Apply everything so reruns are idempotent.

```bash
oc apply -f - <<EOF
apiVersion: v1
kind: Namespace
metadata:
  name: ${SUB_NS}
EOF
oc apply -f - <<EOF
apiVersion: operators.coreos.com/v1
kind: OperatorGroup
metadata:
  name: rhdh-operator-group
  namespace: ${SUB_NS}
spec: {}
EOF
oc apply -f - <<EOF
apiVersion: operators.coreos.com/v1alpha1
kind: Subscription
metadata:
  name: rhdh
  namespace: ${SUB_NS}
spec:
  channel: fast-${STREAM}
  installPlanApproval: Manual
  name: rhdh
  source: redhat-operators
  sourceNamespace: openshift-marketplace
  startingCSV: ${PREV_CSV}
EOF
```

`Manual` makes OLM resolve the initial InstallPlan for `${PREV_CSV}` and stop.
Approve it and wait for that CSV, not for the channel head:

```bash
python3 "${SKILL_DIR}/scripts/operator_upgrade.py" \
  --subscription-namespace "${SUB_NS}" \
  --channel "fast-${STREAM}" \
  --target-csv "${PREV_CSV}"
```

Prove `Manual` held: `installPlanApproval Manual`, and `installedCSV` /
`currentCSV` equal the CSV just approved (`${PREV_CSV}`, or `${TARGET_CSV}` on a
first GA) with `state AtLatestKnown`. When a newer CSV is the channel head, a
plan for it stays unapproved and `RequiresApproval`; when the approved CSV is the
head there is none.

```bash
oc -n "${SUB_NS}" get sub rhdh -o jsonpath='{.spec.installPlanApproval} {.status.installedCSV} {.status.currentCSV} {.status.state}{"\n"}'
oc -n "${SUB_NS}" get installplan -o custom-columns='CSV:.spec.clusterServiceVersionNames[*],APPROVED:.spec.approved,PHASE:.status.phase'
```

A rerun needs the existing Subscription and its CSVs deleted first:
`startingCSV` only applies on the first install and OLM never downgrades, so a
leftover newer `installedCSV` makes this step time out.

First GA of a stream (`x.y.0`, e.g. `2.1.0`): there is no in-stream previous GA.
Skip this step (`⚠️ skip (first GA of the stream)`), subscribe with
`startingCSV: ${TARGET_CSV}`, and approve it with
`--target-csv "${TARGET_CSV}"`.

Then Guest (above), then
`oc -n "${NS}" rollout status deploy/backstage-${CR} --timeout=15m`, then the
restart evidence (above), then verify.
Live: `Operator: deployed previous GA ${PREV_GA}`.

## 2. Upgrade to the target

MODE=rc installs the RC catalog first; MODE=ga skips the installer because step 1
already left the Subscription on `redhat-operators`. Both modes then approve the
pending plan through the same command.

The Operator can only land on the channel head: a GA target that is not the
current head of `fast-${STREAM}` (e.g. `1.10.4` after `1.10.6` shipped) cannot be
smoked here. Skip the Operator steps with `⚠️ skip (not the channel head)`; Helm
still pins the exact chart.

In RC mode only, check the installer's local tools and make the internal
registry reachable. A ROSA hosted-control-plane cluster starts without the
default route, and the installer then loops on
`pinging container registry …: context deadline exceeded`:

```bash
if [ "${MODE}" = rc ]; then
  for t in oc jq yq umoci opm skopeo; do
    command -v "${t}" >/dev/null || { echo "missing ${t}" >&2; exit 1; }
  done
  if [ "$(oc get configs.imageregistry.operator.openshift.io/cluster \
        -o jsonpath='{.spec.managementState}')" != Removed ]; then
    oc patch configs.imageregistry.operator.openshift.io/cluster --type=merge \
      -p '{"spec":{"defaultRoute":true,"disableRedirect":true}}'
  fi
  REG_HOST=$(oc get route default-route -n openshift-image-registry \
    -o jsonpath='{.spec.host}' 2>/dev/null)
  for _ in $(seq 1 24); do
    CODE=$(curl -ks -o /dev/null -w '%{http_code}' "https://${REG_HOST}/v2/")
    { [ "${CODE}" = 200 ] || [ "${CODE}" = 401 ]; } && break
    sleep 5
  done
  case "${CODE}" in
    200|401) ;;
    *) echo "image registry ${REG_HOST} unreachable (HTTP ${CODE}); the IIB flow needs it" >&2
       exit 1 ;;
  esac
fi
```

In RC mode, run the installer with `bash` (`./` exits 126 when the download is
not executable) and `--install-plan-approval Manual`. That flag is accepted on
every release branch (1.9, 1.10, 2.1); dropping it silently re-applies the
Subscription as `Automatic`. Pass `--olm-version v0` on 2.x only: the flag exists
only on 2.x, and the 1.x installer rejects it. On OCP 4.18+ the OLM v1 CRDs exist
and the installer otherwise picks v1, which creates no
CatalogSource/Subscription/CSV for this chain. The v0 path only applies the
Subscription and does not wait, which is the point — the plan must stay pending
for the approval below.

```bash
if [ "${MODE}" = rc ]; then
  OLM_ARG=()
  [ "${STREAM%%.*}" -ge 2 ] && OLM_ARG=(--olm-version v0)
  curl -sSfLO "https://raw.githubusercontent.com/redhat-developer/rhdh-operator/refs/heads/release-${STREAM}/.rhdh/scripts/install-rhdh-catalog-source.sh"
  bash ./install-rhdh-catalog-source.sh -v "${STREAM}" "${OLM_ARG[@]}" \
    --install-plan-approval Manual --install-operator rhdh
fi
python3 "${SKILL_DIR}/scripts/operator_upgrade.py" \
  --subscription-namespace "${SUB_NS}" \
  --channel "fast-${STREAM}" \
  --target-csv "${TARGET_CSV}"
```

The installer repoints the Subscription at the IIB CatalogSource
`rhdh-fast-${STREAM}` and re-applies it without `startingCSV` (which OLM ignores
after the first install anyway), so nothing pins the previous GA. RHDH channel
heads carry `olm.skipRange` over the whole stream, so OLM resolves an upgrade as
one hop straight to the channel head — never through intermediate CSVs.
`operator_upgrade.py` approves only an InstallPlan whose
`spec.clusterServiceVersionNames` contains `${TARGET_CSV}` and waits until that
CSV is `installedCSV` and `Succeeded`. When the pending plan resolves a newer
head (the channel moved past `${TARGET_VER}`), it exits 1 without approving
anything — report that as the reason; do not loosen the target.

The IIB and bundle are internal-registry rebuilds
(`image-registry.openshift-image-registry.svc:5000/rhdh/iib:…`, bundle tag = the
announced bundle digest hex) — expected, not a failure.

Assert the images by digest: the operator Deployment image and the Backstage
Deployment image must carry the announced `@sha256:` digests. Refs may be
rewritten (`registry.redhat.io` → `quay.io`) inside the rebuilt bundle, and the
CSV `containerImage` annotation may be a tag, so compare only the digest; the
operator Deployment is authoritative.

```bash
oc -n "${SUB_NS}" get csv "${TARGET_CSV}" -o jsonpath='{.metadata.annotations.containerImage}{"\n"}'
oc -n "${SUB_NS}" get deploy rhdh-operator -o json \
  | jq -r '.spec.template.spec.containers[0].image | split("@")[-1]'
oc -n "${NS}" rollout status "deploy/backstage-${CR}" --timeout=15m
oc -n "${NS}" get deploy "backstage-${CR}" -o json \
  | jq -r '.spec.template.spec.containers[] | select(.name == "backstage-backend")
           | .image | split("@")[-1]'
```

`operator_upgrade.py` fails fast if an InstallPlan referencing `${TARGET_CSV}`
goes `Failed`. The new operator re-rolls the Backstage Deployment once, so wait
for that rollout before reading the hub digest — otherwise a slow operator
reports the previous image. Then the restart evidence (above): generation +1.
Live: `Operator: deployed target ${TARGET_VER} (RC)` in RC mode,
`Operator: deployed target ${TARGET_VER} (GA)` in GA mode.

## 3. Higher-stream (older branch only)

Skip when this stream is already the newest. Skip when the next stream crosses a
major (`1.x` → `2.x`): the PostgreSQL 18 default breaks an in-place upgrade.
Live skip: `Operator: skipped higher-stream (this stream is newest)` or
`Operator: skipped higher-stream (1.x → 2.x not exercised)`.

Repoint the Subscription from the IIB CatalogSource back to `redhat-operators`
and switch channel in the same patch — that is the customer path to the next
stream's published GA. Changing only the channel would keep the IIB source,
whose channel does not carry `${NEXT_GA_CSV}`.

```bash
python3 "${SKILL_DIR}/scripts/operator_upgrade.py" \
  --subscription-namespace "${SUB_NS}" \
  --source redhat-operators \
  --source-namespace openshift-marketplace \
  --channel "fast-${NEXT_STREAM}" \
  --target-csv "${NEXT_GA_CSV}"
oc -n "${NS}" rollout status "deploy/backstage-${CR}" --timeout=15m
```

Then verify, with the restart evidence (above). Images must be the GA digests.
Live: `Operator: deployed higher-stream GA ${NEXT_GA}`.
