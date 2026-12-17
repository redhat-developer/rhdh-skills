# Catalog-index OCI smoke

Run **before** Helm and Operator. No cluster, no Guest, no packages API.
Do not reimplement unpack or inspect in chat.

`${CATALOG_REPO}` is an rhdh-plugin-catalog checkout that contains
`build/scripts/checkIndexRefsPullable.sh`. The announcement gives two Quay tags
— the CI tag `quay.io/rhdh/plugin-catalog-index:<x.y-N>` and the release tag
`quay.io/rhdh/plugin-catalog-index:<x.y.z>` — plus their digest. Only a **GA**
run uses `registry.access.redhat.com/rhdh/plugin-catalog-index:${RC_VER}`; RC
tags are not pushed there. Do not invent the tag.

## Confirm the digest

Compare the announced digest with **both tags**. Inspecting a `@sha256:` ref
against itself proves nothing:

```bash
RC_TAG="quay.io/rhdh/plugin-catalog-index:2.1-42"     # CI tag
GA_TAG="quay.io/rhdh/plugin-catalog-index:2.1.1"      # release tag
for REF in "${RC_TAG}" "${GA_TAG}"; do
  skopeo inspect --override-arch amd64 --override-os linux \
    --format '{{.Digest}}' "docker://${REF}"
done
```

Stop when either digest differs from the announcement.

On arm64 both skopeo flags are required: `--override-arch amd64` alone still
reports OS `darwin` and fails with `no image found in manifest list for
architecture "arm64"`. The podman shim below needs only `--arch amd64`;
`podman create` and `podman export` already work. An
`image platform (linux/amd64) does not match the expected platform
(linux/arm64)` warning is expected, not a failure.

## Run

Pass the **tag** form (`${RC_TAG}`, not the digest) so the live line can name a
tag:

```bash
"${CATALOG_REPO}/build/scripts/checkIndexRefsPullable.sh" "${RC_TAG}"
```

`--index-json` / `--list-only` are for local tests, not this smoke. Pass
`--debug` only when the user wants the full passing table and timeout-retry
messages on stderr.

The script unpacks into `/tmp/<image>_<tag>` (it ignores `TMPDIR`) and leaves it
behind: remove it afterwards. Never point `--keep-dir` at a stale directory.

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
PATH="${SHIM}:${PATH}" "${CATALOG_REPO}/build/scripts/checkIndexRefsPullable.sh" "${RC_TAG}"
rm -rf "${SHIM}"
```

After the script:

1. Print a live line with real counts and the image tag:
   - `Catalog: inspected N unique refs from plugin-catalog-index:1.10-170`
   - `Catalog: inspected N unique refs from plugin-catalog-index:1.10-170 FAILED M not pullable`
2. Keep the script's **failure** table when present. Do not expect a passing
   table unless the script was run with `--debug`.
3. Exit this agent. Helm and Operator start only after this agent finishes.

Field names are `registryReference` as stored in `index.json` (not `oci://…!package`).
Inspect refs as written (`registry.access.redhat.com`, `ghcr.io`, quay). Do not
rewrite to `registry.redhat.io`. Do not require `tree`. Do not `cd` as a lasting
side effect.
