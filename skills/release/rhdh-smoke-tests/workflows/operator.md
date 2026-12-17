# Operator smoke chain

One Backstage CR namespace (`${NS_OP}`). The OLM Subscription is cluster-wide in
`rhdh-operator`. Fail if CSV `replaces` cannot resolve or an InstallPlan is
`Failed`. After each verify, print a live line (`Operator: deployed …` or
`FAILED`).

One cluster per stream: the operator is AllNamespaces and copies its CSV into
every namespace, so a leftover Subscription/CSV/CatalogSource from another stream
breaks both chains. Remove the other stream's operator first. Never make `rhdh`
(the IIB namespace that CatalogSources point at) a chain namespace.

Catalog source for an RC CSV:
[install-rhdh-catalog-source.sh](https://github.com/redhat-developer/rhdh-operator/blob/release-1.10/.rhdh/scripts/install-rhdh-catalog-source.sh)
— always download from `refs/heads/release-${STREAM}`, never `main` (`main`
rejects `-v` below 2.2).

CSV upgrades (channel / `startingCSV` / InstallPlan) go through
`scripts/operator_upgrade.py`. Do not hand-roll `oc patch` for those.

```bash
NS="${NS_OP}"
SUB_NS=rhdh-operator
CR=redhat-developer-hub
```

## Guest (ConfigMap + CR)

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
    dynamicPlugins:
      - enabled: true
        package: ref://backstage-plugin-auth-backend-module-guest-provider
EOF
```

`v1alpha5` is served on 1.9+ and is required for inline `dynamicPlugins`; use
`v1alpha4` only on 1.8. 1.x omits `dynamicPlugins` — Guest is built in. On 2.x
auth providers are dynamic plugins, so app-config alone registers none.

A later CR patch updates the operator-generated
`backstage-dynamic-plugins-<cr>` ConfigMap. The pod template's
`rhdh.redhat.com/ext-config-hash` covers only watched external objects, so the
Deployment does not roll and the plugin never installs:
`oc -n "${NS}" rollout restart deploy/backstage-${CR}` and wait for it.

## RC (default)

### 1. Install previous GA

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
  installPlanApproval: Automatic
  name: rhdh
  source: redhat-operators
  sourceNamespace: openshift-marketplace
  startingCSV: rhdh-operator.v${PREV_GA}
EOF
oc -n "${SUB_NS}" wait --for=jsonpath='{.status.phase}'=Succeeded \
  "csv/rhdh-operator.v${PREV_GA}" --timeout=15m
```

Then Guest (above), then
`oc -n "${NS}" rollout status deploy/backstage-${CR} --timeout=15m`, then verify.
Live: `Operator: deployed older version ${PREV_GA}`.

### 2. Upgrade to this RC

Before the installer, check its local tools and make the internal registry
reachable. A ROSA hosted-control-plane cluster starts without the default route,
and the installer then loops on `pinging container registry …: context deadline
exceeded`:

```bash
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
```

Then install the RC catalog. Run the script with `bash` (`./` exits 126 when the
download is not executable). Pass `--olm-version v0` on 2.x only: on OCP 4.18+
the OLM v1 CRDs exist and the installer otherwise picks v1, which creates no
CatalogSource/Subscription/CSV for this chain. The 1.x installer has no such
flag and rejects it.

```bash
OLM_ARG=()
[ "${RC_VER%%.*}" -ge 2 ] && OLM_ARG=(--olm-version v0)
curl -sSfLO "https://raw.githubusercontent.com/redhat-developer/rhdh-operator/refs/heads/release-${STREAM}/.rhdh/scripts/install-rhdh-catalog-source.sh"
bash ./install-rhdh-catalog-source.sh -v "${STREAM}" "${OLM_ARG[@]}" --install-operator rhdh
oc -n "${SUB_NS}" wait --for=jsonpath='{.status.state}'=AtLatestKnown \
  sub/rhdh --timeout=15m
RC_CSV=$(oc -n "${SUB_NS}" get sub rhdh -o jsonpath='{.status.installedCSV}')
python3 "${SKILL_DIR}/scripts/operator_upgrade.py" \
  --subscription-namespace "${SUB_NS}" \
  --channel "fast-${STREAM}" \
  --starting-csv "${RC_CSV}"
```

The installer already repoints the Subscription at the IIB CatalogSource
`rhdh-fast-${STREAM}`; `operator_upgrade.py` only pins channel and
`startingCSV`. The IIB and bundle are internal-registry rebuilds
(`image-registry.openshift-image-registry.svc:5000/rhdh/iib:…`, bundle tag = the
announced bundle digest hex) — expected, not a failure.

Assert the RC images by digest: the operator Deployment image and the Backstage
Deployment image must carry the announced `@sha256:` digests. Refs may be
rewritten (`registry.redhat.io` → `quay.io`) inside the rebuilt bundle, and the
CSV `containerImage` annotation may be a tag, so compare only the digest; the
operator Deployment is authoritative.

```bash
oc -n "${SUB_NS}" get csv "${RC_CSV}" -o jsonpath='{.metadata.annotations.containerImage}{"\n"}'
oc -n "${SUB_NS}" get deploy rhdh-operator -o json \
  | jq -r '.spec.template.spec.containers[0].image | split("@")[-1]'
oc -n "${NS}" get deploy "backstage-${CR}" -o json \
  | jq -r '.spec.template.spec.containers[] | select(.name == "backstage-backend")
           | .image | split("@")[-1]'
oc -n "${NS}" rollout status "deploy/backstage-${CR}" --timeout=15m
```

Fail if InstallPlan is `Failed`. Then verify the same CR. The new operator
re-rolls the Backstage Deployment, so wait for it first. Live:
`Operator: deployed latest CI version ${RC_VER} RC`.

### 3. Higher-stream (older branch only)

Skip when this RC is already the newest stream. Skip when the next stream
crosses a major (`1.x` → `2.x`): the PostgreSQL 18 default breaks an in-place
upgrade. Switch to the GA channel of `${NEXT_STREAM}` (`fast-${NEXT_STREAM}`),
latest published GA. Live skip:
`Operator: skipped higher-stream (this stream is newest)` or
`Operator: skipped higher-stream (1.x → 2.x not exercised)`.

```bash
python3 "${SKILL_DIR}/scripts/operator_upgrade.py" \
  --subscription-namespace "${SUB_NS}" \
  --channel "fast-${NEXT_STREAM}" \
  --starting-csv "${NEXT_GA_CSV}"
oc -n "${NS}" rollout status "deploy/backstage-${CR}" --timeout=15m
```

Then verify. Images must be the GA digests. Live:
`Operator: deployed higher-stream GA ${NEXT_GA}`.

## GA run (only if asked)

Same CR namespace. Steps 1–3 all use OperatorHub channels (no IIB): 1.x `fast` /
`fast-1.y`, 2.x `fast-2.y` only — there is no bare `fast` on 2.x. `fast` ↔
`fast-1.y` is the same `operator_upgrade.py --channel` invocation. The hub image
must be `registry.redhat.io/rhdh/…`; the catalog index stays
`registry.access.redhat.com`.
