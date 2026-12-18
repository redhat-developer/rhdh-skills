# Catalog-index OCI smoke

Run **before** Helm and Operator. No cluster, no Guest, no packages API.
Do not reimplement unpack or inspect in chat.

`${CATALOG_REPO}` is an rhdh-plugin-catalog checkout that contains
`build/scripts/checkIndexRefsPullable.sh`. Parent passes `${MODE}` (`rc`|`ga`),
`${INDEX_TAG}` (RC: `quay.io/rhdh/plugin-catalog-index:<x.y-N>` — the index build
from the announcement, not the chart tag; GA:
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
cross-check looks like a mismatch. The chart build and the index build differ. In
RC mode never compare against the `x.y.z` tag — it appears only after the RC; in
GA mode `${INDEX_TAG}` is that tag and must match.

- Same digest: continue.
- Different and `MODE=ga`: `${INDEX_TAG}` is the published `x.y.z` tag and must
  match. Stop.
- Different and `MODE=rc`: the tag was re-pushed after the announcement
  (`2.1-134` was, about a day later). Check that the announced digest still
  exists:

  ```bash
  skopeo inspect --override-arch amd64 --override-os linux \
    --format '{{.Digest}}' "docker://quay.io/rhdh/plugin-catalog-index@${INDEX_DIGEST}"
  ```

  It resolves: report the mismatch with both digests, set `TAG_MOVED=1`, then
  test the announced digest (Run). It is gone: stop.

On arm64 both skopeo flags are required: with no flags skopeo fails with
`no image found in manifest list for architecture "arm64"`, and
`--override-arch amd64` alone fails with
`… architecture "amd64", variant "", OS "darwin"`. The podman shim below needs
only `--arch amd64`; `podman create` and `podman export` already work. An
`image platform (linux/amd64) does not match the expected platform
(linux/arm64)` warning is expected, not a failure.

## Run

Set `IMAGE` once, before anything pulls, then derive `UNPACK_DIR` from it.
`IMAGE` is normally the **tag** form, so the live line can name a tag; on the
moved-tag path (`TAG_MOVED=1` from Confirm the digest) `IMAGE` is the announced
digest instead. The script accepts an `@sha256:` ref like a tag — pull, unpack,
inspect — and the live line still names `${INDEX_TAG##*/}`.

```bash
IMAGE="${INDEX_TAG}"
[ "${TAG_MOVED:-}" = 1 ] && IMAGE="quay.io/rhdh/plugin-catalog-index@${INDEX_DIGEST}"
UNPACK_DIR="/tmp/$(printf '%s' "${IMAGE}" | sed 's|:|_|g; s|/|-|g')"

"${CATALOG_REPO}/build/scripts/checkIndexRefsPullable.sh" "${IMAGE}"
rm -rf "${UNPACK_DIR}"
```

`--index-json` / `--list-only` are for local tests, not this smoke. Pass
`--debug` only when the user wants the full passing table and timeout-retry
messages on stderr.

The script unpacks into `/tmp/<ref>` (`:` → `_`, `/` → `-`, ignores `TMPDIR`)
and never removes it. Without `--keep-dir` the script clears that directory at
the start, so only the `rm -rf "${UNPACK_DIR}"` after the run is needed; leave
other refs alone, a parallel run may be using them. Never point `--keep-dir` at a
stale directory.

## Arm64 host

The script runs a bare `podman pull` and the index is published for linux/amd64
only, so arm64 fails with `no image found in manifest list for architecture
"arm64"`. Put a temporary `podman` shim first on PATH — the image is only
unpacked, never executed, so no emulation is needed. Do not edit the script.

The script also calls `timeout` literally, so macOS needs GNU coreutils:
`gtimeout` alone is not enough. The block below puts its `gnubin` and the
`podman` shim on PATH itself and reuses the `IMAGE` / `UNPACK_DIR` that Run
already set. On arm64 run this block **instead of** the last two lines of Run
(the script call and `rm -rf "${UNPACK_DIR}"`) — one or the other, never both:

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
PATH="${SHIM}:$(brew --prefix coreutils)/libexec/gnubin:${PATH}" \
  "${CATALOG_REPO}/build/scripts/checkIndexRefsPullable.sh" "${IMAGE}"
rm -rf "${SHIM}" "${UNPACK_DIR}"
```

After the script:

1. Print a live line with real counts and the image tag. The tag is
   `${INDEX_TAG##*/}` (the basename, never the full registry ref); a
   digest-pinned run still names it:
   - RC: `Catalog: inspected N unique refs from plugin-catalog-index:2.1-134`
   - GA: `Catalog: inspected N unique refs from plugin-catalog-index:1.10.9`
   - `Catalog: inspected N unique refs from plugin-catalog-index:2.1-134 FAILED M not pullable`
2. When the moved-tag path ran, the completion row gets the suffix
   `(tag re-pushed; tested announced digest sha256:<first 12>)`.
3. Keep the script's **failure** table when present. Do not expect a passing
   table unless the script was run with `--debug`.
4. Exit this agent. Helm and Operator start only after this agent finishes.

Field names are `registryReference` as stored in `index.json` (not `oci://…!package`).
Inspect refs as written (`registry.access.redhat.com`, `ghcr.io`, quay). Do not
rewrite to `registry.redhat.io`. Do not require `tree`. Do not `cd` as a lasting
side effect.
