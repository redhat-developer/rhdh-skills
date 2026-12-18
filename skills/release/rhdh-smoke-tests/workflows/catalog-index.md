# Catalog-index OCI smoke

Run **before** Helm and Operator. No cluster, no Guest, no packages API.
Do not reimplement unpack or inspect in chat.

`${CATALOG_REPO}` is an rhdh-plugin-catalog checkout that contains
`build/scripts/checkIndexRefsPullable.sh`. Parent passes `${INDEX_TAG}` (RC:
`quay.io/rhdh/plugin-catalog-index:<x.y-N>` — the index build from the
announcement, not the chart tag; GA:
`registry.access.redhat.com/rhdh/plugin-catalog-index:<x.y.z>`), `${TARGET_VER}`
(`x.y.z`) and the announced `${INDEX_DIGEST}`. Do not invent the tag.

## Confirm the digest

Compare the announced `${INDEX_DIGEST}` with `${INDEX_TAG}`:

```bash
skopeo inspect --override-arch amd64 --override-os linux \
  --format '{{.Digest}}' "docker://${INDEX_TAG}"
```

Both are **manifest-list** digests. `podman image inspect` prints the
per-architecture child digest for the local platform, not this one, so a manual
cross-check looks like a mismatch. The chart build and the index build differ,
and the `x.y.z` tag appears only after the RC (or at GA): never compare it.

- Same digest: continue.
- Different and `MODE=ga`: `${INDEX_TAG}` is the published `x.y.z` tag and must
  match. Stop.
- Different and `MODE=rc`: the tag was re-pushed after the announcement
  (`2.1-134` was, ~16h later). Check that the announced digest still exists:

  ```bash
  skopeo inspect --override-arch amd64 --override-os linux \
    --format '{{.Digest}}' "docker://quay.io/rhdh/plugin-catalog-index@${INDEX_DIGEST}"
  ```

  It resolves: report the mismatch with both digests, then test the announced
  digest (Run). It is gone: stop.

On arm64 both skopeo flags are required: `--override-arch amd64` alone still
reports OS `darwin` and fails with `no image found in manifest list for
architecture "arm64"`. The podman shim below needs only `--arch amd64`;
`podman create` and `podman export` already work. An
`image platform (linux/amd64) does not match the expected platform
(linux/arm64)` warning is expected, not a failure.

## Run

Pass the **tag** form (`${INDEX_TAG}`) so the live line can name a tag. A
re-pushed tag is tested through the announced digest: the script accepts an
`@sha256:` ref like a tag — pull, unpack, inspect — and the live line still
names `${INDEX_TAG}`.

```bash
IMAGE="${INDEX_TAG}"
# tag re-pushed after the announcement:
# IMAGE="quay.io/rhdh/plugin-catalog-index@${INDEX_DIGEST}"
"${CATALOG_REPO}/build/scripts/checkIndexRefsPullable.sh" "${IMAGE}"
```

`--index-json` / `--list-only` are for local tests, not this smoke. Pass
`--debug` only when the user wants the full passing table and timeout-retry
messages on stderr.

The script unpacks into `/tmp/<ref>` (`:` → `_`, `/` → `-`, ignores `TMPDIR`)
and never removes it. Clear this ref's directory before and after the run; leave
other refs alone, a parallel run may be using them:

```bash
rm -rf "/tmp/$(printf '%s' "${IMAGE}" | sed 's|:|_|g; s|/|-|g')"
```

Never point `--keep-dir` at a stale directory.

## Arm64 host

The script runs a bare `podman pull` and the index is published for linux/amd64
only, so arm64 fails with `no image found in manifest list for architecture
"arm64"`. Put a temporary `podman` shim first on PATH — the image is only
unpacked, never executed, so no emulation is needed. Do not edit the script.

The script also calls `timeout` literally. On macOS install GNU coreutils and put
its `gnubin` on PATH; `gtimeout` alone is not enough.

```bash
SHIM=$(mktemp -d)
REAL_PODMAN=$(command -v podman)
cat > "${SHIM}/podman" <<EOF
#!/bin/sh
if [ "\$1" = pull ]; then
  shift
  exec "${REAL_PODMAN}" pull --arch amd64 "\$@"
fi
exec "${REAL_PODMAN}" "\$@"
EOF
chmod +x "${SHIM}/podman"
PATH="${SHIM}:${PATH}" "${CATALOG_REPO}/build/scripts/checkIndexRefsPullable.sh" "${IMAGE}"
rm -rf "${SHIM}"
```

After the script:

1. Print a live line with real counts and the image tag. A digest-pinned run
   still names `${INDEX_TAG}`:
   - `Catalog: inspected N unique refs from plugin-catalog-index:1.10-NNN`
   - `Catalog: inspected N unique refs from plugin-catalog-index:1.10-NNN FAILED M not pullable`
2. Keep the script's **failure** table when present. Do not expect a passing
   table unless the script was run with `--debug`.
3. Exit this agent. Helm and Operator start only after this agent finishes.

Field names are `registryReference` as stored in `index.json` (not `oci://…!package`).
Inspect refs as written (`registry.access.redhat.com`, `ghcr.io`, quay). Do not
rewrite to `registry.redhat.io`. Do not require `tree`. Do not `cd` as a lasting
side effect.
