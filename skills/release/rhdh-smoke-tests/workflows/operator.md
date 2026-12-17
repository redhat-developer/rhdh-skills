# Operator smoke chain

One Backstage CR namespace (`${NS_OP}`). OLM Subscription stays in
`rhdh-operator` (cluster-wide). Guest ConfigMap **before** the CR (SKILL.md),
then verify. Fail if CSV `replaces` cannot resolve or an InstallPlan is `Failed`.
After each verify, print a live line (`Operator: deployed …` or `FAILED`).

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
first, then the CR with the reference already in `spec` — never patch a CR whose
first pod is starting (two backends race on DB migrations):

```bash
oc create namespace "${NS}"
oc -n "${NS}" create configmap app-config-guest \
  --from-file=app-config-guest.yaml="${SKILL_DIR}/assets/app-config-guest.yaml" \
  --dry-run=client -o yaml | oc apply -f -
cat <<EOF | oc apply -n "${NS}" -f -
apiVersion: rhdh.redhat.com/v1alpha3
kind: Backstage
metadata:
  name: redhat-developer-hub
spec:
  application:
    appConfig:
      configMaps:
        - name: app-config-guest
EOF
```

If the CRD is `v1alpha5`, use that `apiVersion`. Guest + verify. Images:
`registry.redhat.io/rhdh/…`. Live: `Operator: deployed older version ${PREV_GA}`.

If you must patch an existing CR instead, wait for
`oc -n "${NS}" rollout status deploy/redhat-developer-hub` before the patch.

### 2. Upgrade to this RC

Install the RC catalog, then switch the **existing** Subscription (same cluster,
same CR):

```bash
curl -sSLO https://raw.githubusercontent.com/redhat-developer/rhdh-operator/main/.rhdh/scripts/install-rhdh-catalog-source.sh
chmod +x install-rhdh-catalog-source.sh
./install-rhdh-catalog-source.sh -v "${STREAM}" --install-operator rhdh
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
