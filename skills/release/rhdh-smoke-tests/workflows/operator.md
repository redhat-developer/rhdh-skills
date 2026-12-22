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
`registry.access.redhat.com`. The Subscription channel is `fast-${STREAM}`: 1.y
publishes `fast` and `fast-1.y` (same content). 2.y uses `fast-2.y`; a bare
`fast` also exists, but carries 1.y CSVs only (redhat-operators `fast` →
1.10.9), so it would silently install 1.10.z.

One cluster per stream: the operator is AllNamespaces and copies its CSV into
every namespace, so a leftover Subscription/CSV/CatalogSource from another stream
breaks both chains. Remove the other stream's operator first. Never make `rhdh`
(the IIB namespace that CatalogSources point at) a chain namespace.

Catalog source for an RC CSV:
[install-rhdh-catalog-source.sh](https://github.com/redhat-developer/rhdh-operator/blob/release-1.10/.rhdh/scripts/install-rhdh-catalog-source.sh)
(example: `release-1.10`; use `release-${STREAM}`) — always download from
`refs/heads/release-${STREAM}`, never `main` (`main` rejects `-v` below 2.2).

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

## Remove the other stream's operator

Gated and destructive: list it as its own operation in the mutation plan. Touch
only the other stream's resources. Never delete Backstage CRs or namespaces
without asking. Discover first (read-only):

```bash
oc get sub,csv -n rhdh-operator
oc get catalogsource -n openshift-marketplace | grep -E 'rhdh'
oc get backstage -A
```

The installer names its CatalogSource `rhdh-<channel>` (`rhdh-fast-2.1` for
`-v 2.1`); the Subscription is `rhdh` in `rhdh-operator`. Delete only the other
stream's names:

```bash
OTHER_STREAM=1.10   # the stream to remove, never the chain's STREAM
oc delete subscription rhdh -n rhdh-operator --ignore-not-found
oc delete csv -n rhdh-operator -l operators.coreos.com/rhdh.rhdh-operator --ignore-not-found
oc delete catalogsource -n openshift-marketplace \
  "rhdh-fast-${OTHER_STREAM}" "rhdh-${OTHER_STREAM}" rhdh --ignore-not-found
```

## Namespace and OperatorGroup

Apply both idempotently wherever the chain needs the Subscription namespace:
step 1, the first-GA path in step 2, and cross-major X1. The OperatorGroup must
be named exactly `rhdh-operator-group` (all-namespaces); the installer aborts
with "Only one OperatorGroup is allowed per namespace …" otherwise.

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
# 2.y registers Guest as a dynamic plugin; the 1.y CRD has no such field.
# GUEST_MAJOR defaults to the target major; cross-major X1 sets it to 1.
GUEST_MAJOR=${GUEST_MAJOR:-${TARGET_VER%%.*}}
PLUGINS=
if [ "${GUEST_MAJOR}" -ge 2 ]; then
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
`v1alpha4` only on 1.8. 1.y omits `dynamicPlugins` — Guest is built in, and the
CRD prunes the field. On 2.y auth providers are dynamic plugins, so the block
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
operator re-rolls it once more). The same upgrade also re-rolls the local DB
StatefulSet `backstage-psql-${CR}` — a new pod on the same image, expected, not
an extra restart.

```bash
oc -n "${NS}" get deploy "backstage-${CR}" -o jsonpath='{.metadata.generation}{"\n"}'
oc -n "${NS}" get rs -o custom-columns='REV:.metadata.annotations.deployment\.kubernetes\.io/revision,NAME:.metadata.name,DESIRED:.spec.replicas'
oc -n "${NS}" get pods -o custom-columns='NAME:.metadata.name,RESTARTS:.status.containerStatuses[*].restartCount,CREATED:.metadata.creationTimestamp'
```

A superseded ReplicaSet legitimately stays at desired 0. A replaced pod resets
`restartCount`, so compare it against the pod `creationTimestamp`, not the
previous count.

## 1. Install previous GA

First GA of the stream (`x.y.0`, e.g. `2.1.0`): no in-stream previous GA. Skip
this whole step (`⚠️ skip (first GA of the stream)`); step 2 creates the
Namespace/OperatorGroup, the Subscription, the CR and Guest.

Normal path: apply the Namespace and OperatorGroup block (above), then the
Subscription. Apply everything so reruns are idempotent.

```bash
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

`Manual` makes OLM resolve the initial InstallPlan for `${PREV_CSV}`. With a
`startingCSV` it also resolves an upgrade plan for the channel head — sometimes
alongside the initial plan, usually right after it is approved — and that plan
must stay pending. Approve the initial plan and wait for that CSV, not for the
channel head:

```bash
python3 "${SKILL_DIR}/scripts/operator_upgrade.py" \
  --subscription-namespace "${SUB_NS}" \
  --channel "fast-${STREAM}" \
  --target-csv "${PREV_CSV}"
```

Prove `Manual` held: `installPlanApproval Manual`, and `installedCSV` equal to
the CSV just approved (`${PREV_CSV}`, or `${TARGET_CSV}` on a first GA).
`currentCSV` is the resolved channel head, not the approved CSV when the stream
has moved on: when the approved CSV is the head, `currentCSV` equals
`installedCSV` with `state AtLatestKnown`; otherwise it is `${TARGET_CSV}` (or
newer) with `state UpgradePending`, and the plan for that head stays unapproved
at `RequiresApproval` until step 2 approves it.

```bash
oc -n "${SUB_NS}" get sub rhdh -o jsonpath='{.spec.installPlanApproval} {.status.installedCSV} {.status.currentCSV} {.status.state}{"\n"}'
oc -n "${SUB_NS}" get installplan -o custom-columns='CSV:.spec.clusterServiceVersionNames[*],APPROVED:.spec.approved,PHASE:.status.phase'
```

A rerun needs the existing Subscription and its CSVs deleted first:
`startingCSV` only applies on the first install and OLM never downgrades, so a
leftover newer `installedCSV` makes this step time out.

Then Guest (above), then
`oc -n "${NS}" rollout status deploy/backstage-${CR} --timeout=15m`, then the
restart evidence (above), then verify.
Live: `Operator: deployed previous GA ${PREV_GA}`.

## 2. Upgrade to the target

MODE=rc installs the RC catalog first; MODE=ga skips the installer because step 1
already left the Subscription on `redhat-operators`. Both modes then approve the
pending plan through the same command.

First GA of the stream (`x.y.0`): step 1 was skipped, so there is no Subscription
yet. Apply the Namespace and OperatorGroup block (above), then:

- MODE=rc: the RC installer below creates the CatalogSource and the Manual
  Subscription.
- MODE=ga: do the first-GA channel-head check below first, then apply the
  Subscription for the target:

```bash
if [ "${MODE}" = ga ]; then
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
  startingCSV: ${TARGET_CSV}
EOF
fi
```

Then approve `${TARGET_CSV}` with the `operator_upgrade.py` command below. Once
that CSV is `Succeeded`, do Guest (above): ConfigMap + CR, `wait --for=create`,
then continue with the digest/generation block below, `rollout status`, restart
evidence and verify. `GEN_BEFORE` is empty (no CR yet), so the generation poll
below is skipped.

Record the Backstage Deployment generation before approving the upgrade. The new
operator re-rolls the Deployment asynchronously, so `rollout status` right after
`operator_upgrade.py` returns passes against the old generation and the digest
read still returns the previous GA image:

```bash
GEN_BEFORE=$(oc -n "${NS}" get deploy "backstage-${CR}" \
  -o jsonpath='{.metadata.generation}' 2>/dev/null) || true
```

First-GA path: the CR does not exist yet, so this stays empty and the poll below
is skipped.

Derive the OCP minor/arch exactly as the installer does (it builds the IIB tag
from `serverVersion.platform` and falls back to `releaseClientVersion` when
`openshiftVersion` is null), then build `IIB_REF` once for every IIB read:

```bash
OCP_JSON=$(oc version -o json)
OCP_MINOR=$(jq -r '.openshiftVersion' <<< "${OCP_JSON}" \
  | sed -E 's#([0-9]+\.[0-9]+)\..+#\1#')
if [ "${OCP_MINOR}" = null ]; then
  OCP_MINOR=$(jq -r '.releaseClientVersion' <<< "${OCP_JSON}" \
    | sed -E 's#([0-9]+\.[0-9]+)\..+#\1#')
fi
OCP_ARCH=$(jq -r '.serverVersion.platform' <<< "${OCP_JSON}" | sed -E 's#linux/##')
[ "${OCP_ARCH}" = amd64 ] && OCP_ARCH=x86_64
IIB_REF="quay.io/rhdh/iib:${STREAM}-v${OCP_MINOR}-${OCP_ARCH}"
```

The Operator can only land on the channel head. In GA mode, when step 1 ran,
compare its Subscription `status.currentCSV` with `${TARGET_CSV}` before running
the upgrade:

```bash
oc -n "${SUB_NS}" get sub rhdh -o jsonpath='{.status.currentCSV}{"\n"}'
```

Equal: continue. Different: the target is not the current head of
`fast-${STREAM}` (e.g. `1.10.4` after `1.10.6` shipped) — report
`⚠️ skip (not the channel head)` for the Operator target row without invoking
the script, keep step 1's real result, and skip higher-stream with it. Helm still
pins the exact chart.

First-GA path: there is no step 1 Subscription, so check the published channel
head instead:

```bash
python3 "${SKILL_DIR}/scripts/channel_graph.py" channels \
  --ocp "${OCP_MINOR}" --channel "fast-${STREAM}"
```

Head equal to `${TARGET_CSV}`: continue. Anything else: report
`⚠️ skip (not the channel head)` for the Operator target row without invoking
the script, and skip higher-stream with it.

In RC mode only, check the installer's local tools and make the internal
registry reachable. A ROSA hosted-control-plane cluster starts without the
default route, and the installer then loops on
`pinging container registry …: context deadline exceeded`.

The registry patch changes cluster-wide config. It is a separately gated
operation in the mutation plan, not part of "login + Helm + Operator". Record the
original values first, then patch:

```bash
if [ "${MODE}" = rc ]; then
  for t in oc jq yq umoci opm skopeo; do
    command -v "${t}" >/dev/null || { echo "missing ${t}" >&2; exit 1; }
  done
  if [ "$(oc get configs.imageregistry.operator.openshift.io/cluster \
        -o jsonpath='{.spec.managementState}')" != Removed ]; then
    oc get configs.imageregistry.operator.openshift.io/cluster \
      -o jsonpath='{.spec.defaultRoute} {.spec.disableRedirect}{"\n"}'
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

After the chain, revert the registry patch with the recorded values (or report
it left in place): the same `oc patch` with
`-p '{"spec":{"defaultRoute":false,"disableRedirect":false}}'` when both were
`false`; when a value printed empty it was unset, so remove that key instead:

```bash
# remove only the key(s) that printed empty
oc patch configs.imageregistry.operator.openshift.io/cluster --type=json \
  -p='[{"op":"remove","path":"/spec/defaultRoute"},{"op":"remove","path":"/spec/disableRedirect"}]'
```

In RC mode, check the source IIB before installing from it. The installer only
takes the moving `-v ${STREAM}` tag, and a respun bundle keeps the CSV name
`${TARGET_CSV}`, so the CSV name alone cannot tell the announced RC from a later
build. The announced bundle digest is authoritative in the source IIB's FBC:

```bash
if [ "${MODE}" = rc ]; then
  IIB_BUNDLE=$(opm render "${IIB_REF}" \
    | jq -r --arg csv "${TARGET_CSV}" 'select(.schema == "olm.bundle" and .name == $csv) | .image')
  echo "source IIB bundle for ${TARGET_CSV}: ${IIB_BUNDLE:-none}"
fi
```

- Ends in `@${BUNDLE_DIGEST}`: continue.
- Another digest: the IIB moved past the announced RC (respin or later build).
  Do not run the installer. Report the Operator target row
  `⚠️ skip (IIB moved: bundle sha256:<a>, announced sha256:<b>)`, skip
  higher-stream with it, keep step 1's real result, and ask the release owner
  whether a newer RC supersedes this one.
- Empty: the IIB has no `${TARGET_CSV}`. Stop and report it; do not install.
- `BUNDLE_DIGEST` not announced: continue and record `IIB_BUNDLE`; the target
  row can be at best `⚠️ unproven`.

In RC mode, run the installer with `bash` (`./` exits 126 when the download is
not executable) and `--install-plan-approval Manual`. That flag is accepted on
every release branch (1.9, 1.10, 2.1); dropping it silently re-applies the
Subscription as `Automatic`. Pass `--olm-version v0` on 2.y only: the flag exists
only on 2.y, and the 1.y installer rejects it. On OCP 4.18+ the OLM v1 CRDs exist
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

Ignore the installer's closing `run this to create an RHDH instance` snippet
(`developer-hub` in `rhdh-operator`): the chain's CR is `${CR}` in `${NS_OP}`.

The installer repoints the Subscription at the IIB CatalogSource
`rhdh-fast-${STREAM}` and re-applies it without `startingCSV` (which OLM ignores
after the first install anyway), so nothing pins the previous GA. Within a
stream, the channel head's `olm.skipRange` covers the earlier versions of that
stream (v2.1.1: `>=2.1.0 <2.1.1`), so OLM resolves a same-stream upgrade as one
hop to the head. Across a major the path can need an intermediate hop: the RC
IIB today resolves `1.10.9 → 2.1.0 → 2.1.1`. The git CSV's
`>=1.10.0 <2.1.1` is not what OLM uses — the catalog entry is.
`operator_upgrade.py` approves only an InstallPlan whose
`spec.clusterServiceVersionNames` contains `${TARGET_CSV}` and waits until that
CSV is `installedCSV` and `Succeeded`. When the pending plan resolves a newer
head (the channel moved past `${TARGET_VER}`), it exits 1 without approving
anything — report that as the reason; do not loosen the target.

The IIB and bundle are internal-registry rebuilds
(`image-registry.openshift-image-registry.svc:5000/rhdh/iib:…`, bundle tag = the
announced bundle digest hex) — expected, not a failure: the rebuilt bundle has a
different digest of its own, which is why the source IIB check above runs
before the installer. GA mode has no IIB rebuild, so there is nothing to check.

In RC mode, assert the images by digest: the operator Deployment image must end
in `${OPERATOR_DIGEST}` and the Backstage `backstage-backend` image in
`${HUB_DIGEST}`, or in an amd64 child of either. Refs may be rewritten
(`registry.redhat.io` → `quay.io`) inside the rebuilt bundle, and the CSV
`containerImage` annotation may be a tag, so compare only the digest; the
operator Deployment is authoritative. A mismatch is `❌ fail` for the target row.

```bash
# an announced manifest list, or one of its children, both count as a match
digests() { skopeo inspect --raw "docker://${1%@*}@${2}" | jq -r --arg d "${2}" '[$d] + [.manifests[]?.digest] | .[]'; }
oc -n "${SUB_NS}" get csv "${TARGET_CSV}" -o jsonpath='{.metadata.annotations.containerImage}{"\n"}'
OP_IMAGE=$(oc -n "${SUB_NS}" get deploy rhdh-operator -o json \
  | jq -r '.spec.template.spec.containers[0].image')
echo "operator ${OP_IMAGE}"
if [ "${MODE}" = rc ] && [ -n "${OPERATOR_DIGEST}" ]; then
  digests "${OP_IMAGE}" "${OPERATOR_DIGEST}" | grep -qx "${OP_IMAGE##*@}" \
    || echo "FAIL operator ${OP_IMAGE##*@} ≠ announced ${OPERATOR_DIGEST}"
fi
# wait for the new operator's re-roll before reading the hub digest
if [ -n "${GEN_BEFORE}" ]; then
  for _ in $(seq 1 60); do
    GEN=$(oc -n "${NS}" get deploy "backstage-${CR}" -o jsonpath='{.metadata.generation}')
    [ "${GEN}" -gt "${GEN_BEFORE}" ] && break
    sleep 10
  done
  if [ "${GEN}" -le "${GEN_BEFORE}" ]; then
    echo "Backstage Deployment did not re-roll: generation still ${GEN}, expected > ${GEN_BEFORE} after 10m" >&2
    exit 1
  fi
fi
oc -n "${NS}" rollout status "deploy/backstage-${CR}" --timeout=15m
HUB_IMAGE=$(oc -n "${NS}" get deploy "backstage-${CR}" -o json \
  | jq -r '.spec.template.spec.containers[] | select(.name == "backstage-backend") | .image')
echo "hub ${HUB_IMAGE}"
if [ "${MODE}" = rc ]; then
  digests "${HUB_IMAGE}" "${HUB_DIGEST}" | grep -qx "${HUB_IMAGE##*@}" \
    || echo "FAIL hub ${HUB_IMAGE##*@} ≠ announced ${HUB_DIGEST}"
fi
```

A `FAIL` line makes the target row `❌ fail` with that reason; a tag-only image
ref fails as well. A matching hub with `OPERATOR_DIGEST` or `BUNDLE_DIGEST`
unannounced is `⚠️ unproven`, not `✅ pass` (`SKILL.md` Completion).

`operator_upgrade.py` fails fast if an InstallPlan referencing `${TARGET_CSV}`
goes `Failed`. The new operator re-rolls the Backstage Deployment once, ~20 s
after it starts: the generation poll above is what proves it happened.
`rollout status` alone returns instantly against the old generation and the
digest read stays on the previous GA image. Then the restart evidence (above):
generation +1.
Live: `Operator: deployed target ${TARGET_VER} (RC, hub sha256:<first 8>)` in RC mode,
`Operator: deployed target ${TARGET_VER} (GA)` in GA mode.

## 3. Higher-stream (older branch only)

Skip when this stream is already the newest. Skip when the next stream crosses a
major (`1.y` → `2.y`): the default chain does not cross a major; the opt-in
cross-major chain below does. Skip when step 2 was skipped (not the channel head,
or the IIB moved): there is no target to upgrade from. Live skip:
`Operator: skipped higher-stream (this stream is newest)` or
`Operator: skipped higher-stream (1.y → 2.y not exercised)`.

Repoint the Subscription from the IIB CatalogSource back to `redhat-operators`
and switch channel in the same patch — that is the customer path to the next
stream's published GA. Changing only the channel would keep the IIB source,
whose channel does not carry `${NEXT_GA_CSV}`.

Guard the command on `${NEXT_GA_CSV}`: an empty `--target-csv ""` falls back to
approving every pending plan.

```bash
if [ -n "${NEXT_GA_CSV}" ]; then
  GEN_BEFORE=$(oc -n "${NS}" get deploy "backstage-${CR}" \
    -o jsonpath='{.metadata.generation}')
  python3 "${SKILL_DIR}/scripts/operator_upgrade.py" \
    --subscription-namespace "${SUB_NS}" \
    --source redhat-operators \
    --source-namespace openshift-marketplace \
    --channel "fast-${NEXT_STREAM}" \
    --target-csv "${NEXT_GA_CSV}"
  # step 2's generation gate: the higher-stream operator re-rolls asynchronously
  for _ in $(seq 1 60); do
    GEN=$(oc -n "${NS}" get deploy "backstage-${CR}" -o jsonpath='{.metadata.generation}')
    [ "${GEN}" -gt "${GEN_BEFORE}" ] && break
    sleep 10
  done
  if [ "${GEN}" -le "${GEN_BEFORE}" ]; then
    echo "Backstage Deployment did not re-roll: generation still ${GEN}, expected > ${GEN_BEFORE} after 10m" >&2
    exit 1
  fi
  oc -n "${NS}" rollout status "deploy/backstage-${CR}" --timeout=15m
else
  echo "skip higher-stream (no next-stream GA CSV)"
fi
```

Then verify, with the restart evidence (above). Images must be the GA digests.
Live: `Operator: deployed higher-stream GA ${NEXT_GA}`.

## Cross-major chain (opt-in, `XMAJOR=1`)

Only when the user asks for a `1.y` → `2.y` chain and the target is in a 2.y
stream. The default chain never crosses a major. This chain needs its own
cluster: the operator is cluster-wide and OLM never downgrades, so the 1.y
operator cannot coexist with the main chain's 2.y operator. No second cluster:
both Operator cross-major rows are `⚠️ skip (no second cluster)`.

Use `XM_KUBECONFIG` for every command here. `NS_XM_OP`, `SUB_NS` and `CR` keep
the shared-setup values:

```bash
export KUBECONFIG="${XM_KUBECONFIG}"
NS="${NS_XM_OP}"
SUB_NS=rhdh-operator
CR=redhat-developer-hub
XM_FROM_CSV=rhdh-operator.v${XM_FROM}
```

`XM_FROM` is a published 1.y GA (default: head of `fast-${XM_FROM_STREAM}` for
this cluster's OCP minor), `XM_FROM_STREAM=1.10`. The target is the usual
`TARGET_CSV`, RC or GA per `MODE`. Re-run step 2's OCP minor/arch block on this
cluster so `IIB_REF` matches it.

### X1. Install previous-major GA

Apply the Namespace and OperatorGroup block (above), then a Subscription on
`fast-${XM_FROM_STREAM}` from `redhat-operators`, Manual, with
`startingCSV: ${XM_FROM_CSV}`:

```bash
oc apply -f - <<EOF
apiVersion: operators.coreos.com/v1alpha1
kind: Subscription
metadata:
  name: rhdh
  namespace: ${SUB_NS}
spec:
  channel: fast-${XM_FROM_STREAM}
  installPlanApproval: Manual
  name: rhdh
  source: redhat-operators
  sourceNamespace: openshift-marketplace
  startingCSV: ${XM_FROM_CSV}
EOF
python3 "${SKILL_DIR}/scripts/operator_upgrade.py" \
  --subscription-namespace "${SUB_NS}" \
  --channel "fast-${XM_FROM_STREAM}" \
  --target-csv "${XM_FROM_CSV}"
```

Then Guest with the 1.y shape: set `GUEST_MAJOR=${XM_FROM%%.*}` and run the
Guest block (above), so it omits `dynamicPlugins` (the 1.y CRD prunes it). Then
`rollout status`, the restart evidence (above), and verify:

```bash
GUEST_MAJOR=${XM_FROM%%.*}
# run the Guest block (above) here, then:
unset GUEST_MAJOR
oc -n "${NS}" rollout status "deploy/backstage-${CR}" --timeout=15m
python3 "${SKILL_DIR}/scripts/verify_ns.py" --namespace "${NS}"
```

Live: `Operator: deployed previous-major GA ${XM_FROM}`.

### X2. Upgrade to the target, keeping PostgreSQL 15

Record the PostgreSQL 15 image, the data PVC UID and the Backstage Deployment
generation before the upgrade. `PG15_IMAGE` must be a digest-pinned
`postgresql-15` ref; anything else: stop and report.

```bash
PG15_IMAGE=$(oc -n "${NS}" get sts "backstage-psql-${CR}" \
  -o jsonpath='{.spec.template.spec.containers[0].image}')
PVC_UID=$(oc -n "${NS}" get pvc "data-backstage-psql-${CR}-0" \
  -o jsonpath='{.metadata.uid}')
GEN_BEFORE=$(oc -n "${NS}" get deploy "backstage-${CR}" \
  -o jsonpath='{.metadata.generation}')
echo "PG15 ${PG15_IMAGE} PVC ${PVC_UID} generation ${GEN_BEFORE}"
```

MODE=rc: run step 2's RC blocks — registry route prep (its own gated operation),
the source IIB check and the installer with `-v "${STREAM}"` (the 2.y stream,
`--olm-version v0`, `--install-plan-approval Manual`). MODE=ga: no installer;
the Subscription stays on `redhat-operators`.

The installer re-applies the Subscription, so patch the PostgreSQL override
after it, then read it back. The merge patch replaces the whole `env` list;
that is fine here because the chain sets no other env:

```bash
oc patch sub rhdh -n "${SUB_NS}" --type=merge \
  -p '{"spec":{"config":{"env":[{"name":"RELATED_IMAGE_postgresql","value":"'"${PG15_IMAGE}"'"}]}}}'
oc -n "${SUB_NS}" get sub rhdh -o jsonpath='{.spec.config.env}{"\n"}'
```

The value must be `${PG15_IMAGE}`. `RELATED_IMAGE_postgresql` must exist in the
target CSV's operator deployment env. Check the bundle before the run:

```bash
git -C ~/Repos/rhdh-operator grep -n RELATED_IMAGE_postgresql upstream/release-2.1
```

or the CSV once it appears:

```bash
oc -n "${SUB_NS}" get csv "${TARGET_CSV}" -o json \
  | jq -e '.spec.install.spec.deployments[].spec.template.spec.containers[].env[]?
           | select(.name == "RELATED_IMAGE_postgresql")'
```

Compute the OLM hops. RC reads the source IIB's FBC; GA reads the published
catalog. Exit 1 means no upgrade path: the X2 row is `❌ fail` with that reason.

```bash
if [ "${MODE}" = rc ]; then
  opm render "${IIB_REF}" > "${TMPDIR:-/tmp}/iib.json"
  GRAPH=(--fbc "${TMPDIR:-/tmp}/iib.json")
else
  GRAPH=(--ocp "${OCP_MINOR}")
fi
HOPS=$(python3 "${SKILL_DIR}/scripts/channel_graph.py" path "${GRAPH[@]}" \
  --channel "fast-${STREAM}" --from "${XM_FROM_CSV}" --to "${TARGET_CSV}")
RC=$?
if [ "${RC}" -eq 1 ]; then
  echo "no OLM upgrade path ${XM_FROM_CSV} -> ${TARGET_CSV}" >&2
  exit 1
elif [ "${RC}" -ne 0 ]; then
  echo "channel graph lookup failed (exit ${RC})" >&2
  exit "${RC}"
fi
printf '%s\n' "${HOPS}"
```

Approve one hop per call, in order. The first call switches the channel (and,
in GA mode, the source back to `redhat-operators`; in RC mode the installer
already repointed the source):

```bash
FIRST=1
while IFS= read -r HOP; do
  [ -n "${HOP}" ] || continue
  ARGS=(--subscription-namespace "${SUB_NS}" --channel "fast-${STREAM}" --target-csv "${HOP}")
  if [ "${FIRST}" = 1 ] && [ "${MODE}" = ga ]; then
    ARGS+=(--source redhat-operators --source-namespace openshift-marketplace)
  fi
  python3 "${SKILL_DIR}/scripts/operator_upgrade.py" "${ARGS[@]}" || exit 1
  FIRST=0
done <<< "${HOPS}"
```

After the last hop, run step 2's generation poll, `rollout status` and RC digest
assertions (operator / hub) with the `GEN_BEFORE` recorded above. The source-IIB
bundle check already ran before the installer.

The 1.y CR has no `dynamicPlugins` (the 1.y CRD pruned it). Patch the CR with the
2.y Guest block and roll it yourself: this is the customer's migration step,
expected, not a finding.

```bash
oc -n "${NS}" patch backstage "${CR}" --type=merge \
  -p '{"spec":{"application":{"dynamicPlugins":[{"enabled":true,"package":"ref://backstage-plugin-auth-backend-module-guest-provider"}]}}}'
oc -n "${NS}" rollout restart "deploy/backstage-${CR}"
oc -n "${NS}" rollout status "deploy/backstage-${CR}" --timeout=15m
```

PostgreSQL evidence: the StatefulSet image must still be the recorded PG15
digest, the data PVC UID unchanged, `SHOW server_version` 15.x, and the DB pod
not crash-looping (`verify_ns.py` catches that). Any failure makes the X2 row
`❌ fail`.

```bash
PG_IMAGE_AFTER=$(oc -n "${NS}" get sts "backstage-psql-${CR}" \
  -o jsonpath='{.spec.template.spec.containers[0].image}')
PVC_UID_AFTER=$(oc -n "${NS}" get pvc "data-backstage-psql-${CR}-0" \
  -o jsonpath='{.metadata.uid}')
echo "PG ${PG_IMAGE_AFTER} (was ${PG15_IMAGE}); PVC ${PVC_UID_AFTER} (was ${PVC_UID})"
[ "${PG_IMAGE_AFTER}" = "${PG15_IMAGE}" ] || echo "FAIL PostgreSQL image changed"
[ "${PVC_UID_AFTER}" = "${PVC_UID}" ] || echo "FAIL PostgreSQL PVC replaced"
oc -n "${NS}" exec "backstage-psql-${CR}-0" -- psql -X -U postgres -tAc 'SHOW server_version'
```

Then verify and record restart evidence (above). The packages count right
after X2 is the 1.y index's until the hourly `extensions-package-provider`
refresh (SKILL.md Gotchas) — not a failure, and not comparable with a fresh
2.y install's count:

```bash
python3 "${SKILL_DIR}/scripts/verify_ns.py" --namespace "${NS}"
```

Live: `Operator: deployed cross-major ${XM_FROM} → ${TARGET_VER} (RC, hub sha256:<first 8>; via <intermediate hops>; PostgreSQL 15 kept)`,
adding `via <intermediate hops>` only when the path had more than one hop; GA
uses `(GA; …)`.

Append these rows after the seven standard rows when `XMAJOR=1`:

```
| ✅ pass | Install Operator previous-major GA 1.10.9 |
| ✅ pass | Upgrade Operator cross-major 1.10.9 → 2.1.1 (RC, hub sha256:65985a07; via 2.1.0; PostgreSQL 15 kept) |
```

The `RELATED_IMAGE_postgresql` override is cluster-wide. Leave it on the
cross-major cluster and say so in the report; do not revert it.
