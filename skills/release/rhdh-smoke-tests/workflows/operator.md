# Operator smoke chain

One Backstage CR namespace (`${NS_OP}`). OLM Subscription stays in
`rhdh-operator` (cluster-wide). Guest ConfigMap, plus the Guest plugin on 2.x,
goes into the CR at creation (SKILL.md), then verify. Fail if CSV `replaces`
cannot resolve or an InstallPlan is `Failed`. After each verify, print a live
line (`Operator: deployed …` or `FAILED`).

One cluster per stream: the operator is AllNamespaces and copies its CSV into
every namespace, so a leftover Subscription/CSV/CatalogSource from another stream
breaks both chains. Remove the other stream's operator first. Never make `rhdh`
(the IIB namespace that CatalogSources point at) a chain namespace.

Catalog source for an RC CSV:
[install-rhdh-catalog-source.sh](https://github.com/redhat-developer/rhdh-operator/blob/main/.rhdh/scripts/install-rhdh-catalog-source.sh)

CSV upgrades (channel / `startingCSV` / InstallPlan) go through
`scripts/operator_upgrade.py`. Do not hand-roll `oc patch` for those.

```bash
NS="${NS_OP}"
SUB_NS=rhdh-operator
```

## RC (default)

### 1. Install previous GA

OperatorHub channel `fast` (or `fast-${STREAM}`). Create the Guest ConfigMap
first, then the CR with everything already in `spec` — never patch a CR whose
first pod is starting (two backends race on DB migrations). 2.x also needs the
Guest plugin inline, and inline `dynamicPlugins` exists only in `v1alpha5`:

```bash
oc create namespace "${NS}"
oc -n "${NS}" create configmap app-config-guest \
  --from-file=app-config-guest.yaml="${SKILL_DIR}/assets/app-config-guest.yaml" \
  --dry-run=client -o yaml | oc apply -f -
cat <<EOF | oc apply -n "${NS}" -f -
apiVersion: rhdh.redhat.com/v1alpha5
kind: Backstage
metadata:
  name: redhat-developer-hub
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

1.x uses `apiVersion: rhdh.redhat.com/v1alpha3` and omits `dynamicPlugins` —
Guest is built in. Then verify. Images: `registry.redhat.io/rhdh/…`. Live:
`Operator: deployed older version ${PREV_GA}`.

A later CR patch updates the `backstage-dynamic-plugins-<cr>` ConfigMap but does
not roll the Deployment (no checksum annotation), so the plugin never installs:
`oc -n "${NS}" rollout restart deploy/backstage-redhat-developer-hub` and wait.
For an app-config patch while the first pod starts, wait for
`oc -n "${NS}" rollout status deploy/backstage-redhat-developer-hub` first.

### 2. Upgrade to this RC

Before the installer, check its local tools and make the internal registry
reachable. A ROSA hosted-control-plane cluster starts without the default route,
and the installer then loops on `pinging container registry …: context deadline
exceeded`:

```bash
for t in oc jq yq umoci opm skopeo podman; do
  command -v "${t}" >/dev/null || { echo "missing ${t}" >&2; exit 1; }
done
oc patch configs.imageregistry.operator.openshift.io/cluster --type=merge \
  -p '{"spec":{"defaultRoute":true,"disableRedirect":true}}'
REG_HOST=$(oc get route default-route -n openshift-image-registry -o jsonpath='{.spec.host}')
for _ in $(seq 1 24); do
  CODE=$(curl -ks -o /dev/null -w '%{http_code}' "https://${REG_HOST}/v2/")
  { [ "${CODE}" = 200 ] || [ "${CODE}" = 401 ]; } && break
  sleep 5
done
```

Then install the RC catalog and switch the **existing** Subscription (same
cluster, same CR). Run the script with `bash`: `./` exits 126 when the
downloaded file is not executable.

```bash
curl -sSLO https://raw.githubusercontent.com/redhat-developer/rhdh-operator/main/.rhdh/scripts/install-rhdh-catalog-source.sh
bash ./install-rhdh-catalog-source.sh -v "${STREAM}" --install-operator rhdh
python3 "${SKILL_DIR}/scripts/operator_upgrade.py" \
  --subscription-namespace "${SUB_NS}" \
  --channel "fast-${STREAM}" \
  --starting-csv "${RC_CSV}"
```

`${RC_CSV}` comes from the IIB / `oc get csv` — do not invent it. Then verify
the same CR. Fail if InstallPlan is `Failed`. Live:
`Operator: deployed latest CI version ${RC_VER} RC`.

### 3. Higher-stream (older branch only)

Skip when this RC is already the newest stream. Skip when the next stream
crosses a major (`1.x` → `2.x`): the chart changed and PostgreSQL defaults to
18, so an in-place upgrade is not this smoke. Switch to the GA channel of
`${NEXT_STREAM}` (`fast-${NEXT_STREAM}`), latest published GA. Live skip:
`Operator: skipped higher-stream (this stream is newest)` or
`Operator: skipped higher-stream (1.x → 2.x not exercised)`.

```bash
python3 "${SKILL_DIR}/scripts/operator_upgrade.py" \
  --subscription-namespace "${SUB_NS}" \
  --channel "fast-${NEXT_STREAM}" \
  --starting-csv "${NEXT_GA_CSV}"
```

Then verify. Images must be `registry.redhat.io/rhdh/…`. Live:
`Operator: deployed higher-stream GA ${NEXT_GA}`.

## GA run (only if asked)

Same CR namespace. Steps 1–3 all use OperatorHub `fast` / `fast-1.y` (no IIB).
`fast` ↔ `fast-1.y` is the same `operator_upgrade.py --channel` invocation.
Every step must pull `registry.redhat.io/rhdh/…`.
