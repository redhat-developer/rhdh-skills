# Base-image and RPM update workflow

Before any non-analysis run, follow the write gate in [SKILL.md](../SKILL.md): state each operation, get approval, execute, report every outcome. The commands below describe what an approved run does; printing one authorizes nothing.

## Goal

Refresh **base images** and **RPM lockfiles** in the GitHub hub/operator/must-gather repos, then pin **plugin-catalog** Node and **overlays** `versions.json` when those checkouts are named:

| Repo | Node / Go source | RPM containerfile |
|------|------------------|-------------------|
| rhdh | `build/containerfiles/Containerfile` or `docker/Dockerfile` (release-1.9) | `build/containerfiles/Containerfile` or `.rhdh/docker/Dockerfile` |
| rhdh-operator | `go.mod` `toolchain` aligned with `ubi10/go-toolset` on **main** and **release-*** (within the branch's Go line); the `go` directive and the Renovate `constraints.go` pin only on **main**, together | root `Dockerfile` (main, release-2.*, later); `.rhdh/docker/Dockerfile` on release-1.* |
| rhdh-must-gather | `go.mod` `toolchain` aligned with `ubi10/go-toolset` on **main** and **release-2.*** (within the branch's Go line); the `go` directive and the Renovate `constraints.go` pin only on **main**, together (no Go on release-1.*) | `Containerfile` |
| rhdh-plugin-catalog | `builder.Containerfile` FROM + `.nvm/` + `konflux.additional-tags` `node-v*` | none |
| rhdh-plugin-export-overlays | `versions.json` `node` | none |

Upstream helper scripts live in GitLab midstream [rhidp/rhdh](https://gitlab.cee.redhat.com/rhidp/rhdh). For RHDH 1.y, branch is `rhdh-<stream>-rhel-9`; for RHDH 2.y, branch is either `main` or `release-2.y`. 

## Prerequisites

- `jq`, `skopeo`, `curl`, `git`
- `podman` for rhdh node header version detection (see `.nvm/releases/README.adoc`)
- `gh` when `updateBaseImages.sh` opens PRs (`--pr`, the default)
- `python3` and `pip` when `rpm-lockfile-prototype` is not already installed
- Registry auth for base image queries: `docker login registry.redhat.io` (or `skopeo login`)

Install `rpm-lockfile-prototype` manually when needed:

```bash
python3 -m pip install --user https://github.com/konflux-ci/rpm-lockfile-prototype/archive/refs/heads/main.zip 2>/dev/null
```

On Fedora/RHEL hosts, `dnf install podman skopeo python3-dnf` may also be required for lockfile generation.

## Branch mapping

Accepted `-b` values: `main` or any `release-*` branch (e.g. `release-1.9`, `release-1.10`, `release-2.1`).

| GitHub branch (`-b`) | GitLab scripts branch (`-sb` for `updateBaseImages.sh`) | plugin-catalog GitLab branch |
|----------------------|---------------------------------------------------------|------------------------------|
| `main` | `main` | `main` |
| `release-2.Y` | `release-2.Y` | `release-2.Y` |
| `release-1.Y` | `rhdh-1.Y-rhel-9` | `rhdh-1.Y-rhel-9` |

Verify the target branch exists in each repo before running.

## Run the bundled script

**Execute** [scripts/base-images-and-rpms.sh](../scripts/base-images-and-rpms.sh); do not reimplement the workflow inline.

```bash
SKILL=/path/to/installed/rhdh-base-images   # under 1-rhdh-skills checkout
chmod +x "${SKILL}/scripts/base-images-and-rpms.sh"

# All three repos under a parent directory
"${SKILL}/scripts/base-images-and-rpms.sh" -b release-1.10 --parent-dir ~/RHDH

# A RHEL 10-based stream
"${SKILL}/scripts/base-images-and-rpms.sh" -b release-2.1 --parent-dir ~/RHDH

# Explicit paths and on-disk tools
"${SKILL}/scripts/base-images-and-rpms.sh" -b main \
  --update-base-images-script ~/RHDH/rhdh/build/scripts/updateBaseImages.sh \
  --rpm-lockfile-prototype ~/.local/bin/rpm-lockfile-prototype \
  ~/RHDH/rhdh \
  ~/RHDH/rhdh-operator \
  ~/RHDH/rhdh-must-gather
```

### Flags

| Flag | Purpose |
|------|---------|
| `-b`, `--branch` | **Required.** `main` or `release-*` |
| `--update-base-images-script PATH` | Use local `updateBaseImages.sh` (expects `createPR.sh` alongside; fetches if missing) |
| `--rpm-lockfile-prototype PATH` | Use local binary; otherwise `~/.local/bin/rpm-lockfile-prototype` or pip install |
| `--parent-dir PATH` | Auto-discover `1-rhdh`, `1-rhdh-operator`, `1-must-gather` (and common aliases) |
| `REPO_DIR ...` | Explicit repo checkouts |
| `--skip-base` / `--skip-rpm` | Run only one half of the workflow |
| `--dirty` | Allow dirty trees for `updateBaseImages.sh` |
| `--push` | Let `updateBaseImages.sh` push when branch policy allows (still uses `--pr` fallback) |
| `--no-pr` | Commit locally with `--no-push` only |
| `--dry-run` | Print commands without executing |
| `--analyze` | Read-only scan via `analyze-base-images.sh` (no `-b` required; defaults scripts to `main`) |

**Default:** base image updates use `--pr --no-push` (local commits + PR creation, no push). RPM lockfile and node header changes are committed and **pushed to the same open `chore/automated-update-base-images-*` PR branch** when one exists; otherwise a `chore/automated-update-repo-deps/<branch>` PR is opened.

## Analyze without updating

Use `--analyze` to scan Containerfiles and Dockerfiles without checkout, commits, or registry writes:

```bash
"${SKILL}/scripts/base-images-and-rpms.sh" --analyze --parent-dir ~/RHDH

# Optional: match GitLab scripts branch to a release line
"${SKILL}/scripts/base-images-and-rpms.sh" --analyze -b release-1.10 --parent-dir ~/RHDH
```

Or run the analyzer directly:

```bash
"${SKILL}/scripts/analyze-base-images.sh" \
  -s /path/to/rhidp/rhdh/build/scripts \
  -w ~/RHDH/rhdh \
  -w ~/RHDH/rhdh-operator
```

The analyzer reports **current vs latest** per `FROM` line, flags malformed tags, and warns on **UBI minor skew** within a file. Tags must be `major.minor-buildid` or `x.y.z-buildid`; bare numeric registry tags are ignored (same rules as `updateBaseImages.sh`). Requires `skopeo login registry.redhat.io`.

Each registry `FROM` needs a comment URL on the line above:

```containerfile
# https://registry.access.redhat.com/ubi10/nodejs-24
FROM registry.access.redhat.com/ubi10/nodejs-24:10.0-...@sha256:... AS skeleton
```

For **rhdh**, paths under `e2e-tests/` and `.ci/` are excluded from scans.

## Workflow

1. Pick branch (`-b`).
2. Ensure local clones are fetched and clean enough for `updateBaseImages.sh` (or pass `--dirty`).
3. Run the script on all three repos.
4. Review open PRs — each should include base image, `rpms.lock.yaml`, and (for rhdh) node header updates when applicable.
5. Human merges PRs; do **not** push directly to protected branches without review.

The bundled script's fixed automation PR title and body are authored artifacts,
not runtime agent prose. Keep them under the repository's static prose linter in
flavored mode. The `gh pr create` call transports those fixed strings and
must not invoke an editor during an automation run.

## What each step does

### Base images (`updateBaseImages.sh`)

Mirrors [weekly-maintenance.sh](https://gitlab.cee.redhat.com/rhidp/rhdh/-/blob/main/build/ci/weekly-maintenance.sh) upstream section:

```bash
updateBaseImages.sh -w REPO_ROOT -b BRANCH -sb SCRIPTS_BRANCH -maxdepth 5 --pr
```

`-maxdepth 5` reaches `.rhdh/docker/Dockerfile` in the operator repo as well as top-level containerfiles.

`updateBaseImages.sh` calls `createPr()` once per image bump; upstream `createPR.sh` runs `gh pr view --web` on **every** call, which re-opens the same PR URL. This skill sets `GITLAB_PIPELINE=true` during `updateBaseImages.sh` to suppress that, then opens each repo's PR once in the browser when `--pr` is in effect.

### RPM lockfiles (`rpm-lockfile-prototype`)

Matches each repo's GitHub Action, then commits and pushes to the automation PR:

```bash
# Bump rotating OpenShift clients N-el9-beta URLs in rpms.in.yaml first,
# capped at the latest released 4.y (4.21-el9-beta 404s once 4.22-el9-beta
# is the newest released stream still on the mirror). Do not follow
# unreleased directories such as 4.23-el9-beta or 5.1-el9-beta.
# Layered install onto the base image:
rpm-lockfile-prototype -f CONTAINERFILE rpms.in.yaml
# Empty --installroot (operator rpm-builder): do not pass -f
rpm-lockfile-prototype --bare rpms.in.yaml
git add rpms.in.yaml rpms.lock.yaml
git commit -s -m "chore: update rpms.lock.yaml [skip-build]"
git push origin <chore/automated-update-base-images-*>   # same PR as base images
```

When no base-images PR exists (e.g. `--skip-base`), the script uses `chore/automated-update-repo-deps/<branch>` and opens a PR.

`rpm-lockfile-prototype` often logs `No sources found for <pkg>` when the matching source RPM is unpublished (commonly `kernel-headers` and `efi-srpm-macros`). The bundled script drops those lines. Never list them as remaining risks; Konflux still consumes the binary lockfile.

### Node headers (rhdh, then catalog and overlays)

When the UBI Node builder image (`ubi9/nodejs-*` today; `ubi10/nodejs-*` when
that line ships) in `build/containerfiles/Containerfile` (or `docker/Dockerfile`
on release-1.9) ships a different Node version than `.nvmrc` / `.nvm/releases/`,
the script:

1. Reads `node --version` from the updated builder image (`podman`/`docker`)
2. Downloads `https://nodejs.org/dist/<version>/node-<version>-headers.tar.gz` into `.nvm/releases/`
3. Updates `.nvmrc` (version without `v` prefix) and `.nvm/releases/README.adoc` (version only — the README's "As of the last commit, this version is …" line carries no date, so it changes only when the version changes; a dated line would open date-only MRs like catalog !1070)
4. Removes stale `node-v*-headers.tar.gz` files and pushes to the same automation PR
5. When a plugin-catalog checkout is in the same run, pins
   `builder.Containerfile` `/rhocp/4.N/` to the latest released OpenShift 4.y,
   pins FROM to the rhdh UBI Node image, and rewrites
   `konflux.additional-tags` `node-v*` (no `[skip-build]`). When that
   Containerfile changed, increment `release="N"` and the matching `X.Y-N`
   additional tag once, and set `.tekton/plugin-catalog-builder*.yaml`
   `BASE_IMAGES` to the same FROM image. Headers are the
   image `node --version`, or the newer `nodejs` RPM from `dnf repoquery`
   inside that image when the Containerfile `dnf`-installs `nodejs` before the
   headers `RUN`. Copy rhdh `.nvm/` only when it is at least that version.
6. When an overlays checkout is in the same run, sets `versions.json` `node` to
   that `.nvmrc` value

See [rhdh `.nvm/releases/README.adoc`](https://github.com/redhat-developer/rhdh/blob/main/.nvm/releases/README.adoc). On **release-1.9**, headers come from `docker/Dockerfile` (`ubi9/nodejs-22`), not Node 24.

### Go toolchain (rhdh-operator main and release-*; rhdh-must-gather main and release-2.*)

On **rhdh-operator `main` and `release-*`**, and on **rhdh-must-gather `main` and `release-2.*`**, after base image bumps, reads `go version` from the `ubi9/go-toolset` or `ubi10/go-toolset` image and updates `go.mod` **only when that version is newer than the current `toolchain` line and within the branch's Go line** — on `main` the (possibly just-bumped) `go` directive, on `release-*` the newer of the `constraints.go` pin in `.github/renovate.json` and the frozen `go` directive. Must-gather `release-1.*` has no Go module (Rust websocat builder) and is skipped. Operator reads `.rhdh/docker/Dockerfile` on release-1.* and the root `Dockerfile` otherwise; must-gather reads the root `Containerfile`. When `go.mod` has no `toolchain` line, one is inserted. The lines look like:

```text
go 1.26.0
toolchain go1.26.4
```

Three rules, one Go line (questions → [rhdh-operator `docs/go-version-policy.md#tldr`](https://github.com/redhat-developer/rhdh-operator/blob/main/docs/go-version-policy.md#tldr), the authoritative policy this implements):

- **Go line — the Renovate pin, respected on every branch.** `constraints.go` in `.github/renovate.json` (`1.26` in rhdh-operator and rhdh-must-gather today) declares the repo's Go line. The `.y` value moves on `main` only, and a minor bump on `main` updates the pin in the same commit — `go`, `toolchain`, `godebug`, and `constraints.go` together (a stale pin is repaired the same way). On a `release-*` branch the `.y` value never moves: `go` and `toolchain` stay within the newer of the pin and the branch's `go` directive (RHIDP-18915). The exception path: when a security fix raises a release branch's go line (1.26 → 1.27.1, with the pin raised to match), later weekly runs then align `toolchain` to patch releases of that new, larger line — if 1.27.4 lands in a future UBI 10.3 go-toolset update, we grab it. Otherwise, as long as the base image still ships a Go compatible with the line, a newer minor is not needed; report a crossed line as a gap, not as drift to fix.
- **`go` directive — `main` only, pin included.** Never bump it on a `release-*` branch, not even when the image is newer and not as hygiene. It is the branch's declared compatibility surface, a hard floor for everyone building the branch, and it selects the GODEBUG defaults baked into the binary. The only exception is a **security fix** that cannot land without it: that arrives as Renovate's PR, evaluated against `constraints.go`, with the bump and the pin in the same PR. A routine dependency update that would need a higher `go` directive is skipped on a release branch, never landed here.
- **`toolchain` directive — every in-scope branch, within the Go line.** Track the image's Go release only up to the branch's Go line: patch releases within the line are how the branch keeps standard-library and compiler security fixes. **Never bump `toolchain` across a Go minor on `release-*`**: Hermeto resolves gomod dependencies against the pinned go line and fails the Konflux build on a newer-minor toolchain (`Required/recommended Go toolchain version '…' is not supported yet`, RHIDP-18915), and Renovate pins golang-version to patch updates within `constraints.go` for the same reason. When the image's Go is a newer minor than the line, leave `toolchain` untouched and report the gap. `godebug`, not the toolchain pin, is what preserves the branch's runtime semantics. A newer pin already present (for example from Renovate) is valid; leave it.
- **`godebug` — moves with `go` on `main`, never touched off it.** On `main`, set `default=go<major>.<minor>` in the same edit as the `go` directive: the pin must equal it, and a stale pin is repaired. Every release branch inherits the pin at branch cut and keeps it for the branch's lifetime (rhdh-operator `docs/go-version-policy.md`).

A `go` directive older than the image's Go is the normal, intended state when the image crosses the Go line on a release branch: the compiler and standard library come from the image regardless, and the `toolchain` line stays on the branch's Go line. Report the gap as expected, not as drift to fix.

Do not downgrade. Konflux builds with the local toolchain; matching the image is not required.

After editing, run `go mod tidy` with the Go from the go-toolset image — the compiler that builds the branch; the script runs it inside that image — then commit `go.mod` and `go.sum` together, plus `.github/renovate.json` when the pin moved. Review the tidy diff and keep only the intended change. `go mod tidy` also rewrites the `go` directive when a module in the graph declares a higher language version: if that happens, restore `go.mod`/`go.sum` and report the component as unresolved instead of letting the floor move silently. If tidy cannot run (no container runtime, no network), restore the files and report the component as unresolved rather than pushing an untidied module.

### helm_version pin (rhdh chart publish; plugin-catalog builder)

helm is installed from a pinned `get.helm.sh` release in two places: rhdh
`build/helm/prepare.sh` (`helm_version=`, GitLab rhidp/rhdh, every active
branch — this is what the publish-helm Konflux task runs) and plugin-catalog
`build/containerfiles/builder.Containerfile` (`ENV helm_version=`). When a
checkout carrying either file is in the run:

1. Read the current pin from every in-scope branch of both files.
2. Get the latest helm **v3** from
   `https://api.github.com/repos/helm/helm/releases?per_page=100` (first
   `v3.*` tag that is not a pre-release; skip `v4.*`).
3. Rewrite `helm_version="vX.Y.Z"` where stale — same PR as the base-image
   bump, same branch stream.
4. Verify with `curl -fsSI "https://get.helm.sh/helm-vX.Y.Z-linux-amd64.tar.gz"`
   that the pinned tarball exists.

The two files must stay on the same version so chart releases and builder
images behave identically. `oc` (rhocp/4.N RPM) and podman (base image
appstream) are not part of this step.

## Anti-patterns

- Pushing without human review.
- Running on a branch that does not exist in one of the in-scope repos.
- Omitting `registry.redhat.io` login before base image updates.
- Committing `rpms.lock.yaml` without checking the base image minor (e.g. UBI `9.8`) still matches `rpms.in.yaml` repo URLs.
- Regenerating `rpms.lock.yaml` while `rpms.in.yaml` still points at a vanished OpenShift `N-el9-beta` directory (hermeto FetchError on `openshift-clients`).
- Solving an `--installroot` Containerfile with `-f` (image rpmdb). openssl then lands without glibc/coreutils; hermetic `dnf install --installroot` fails with `nothing provides`. Use `--bare`.
- Bumping `rpms.in.yaml` or catalog `builder.Containerfile` `/rhocp/4.N/` to an unreleased OpenShift stream (`4.23`, `5.1`). Those RPMs are signed with a key UBI 9 microdnf cannot verify. Stay on the latest released 4.y.
- Treating `rpm-lockfile-prototype` `No sources found for` / "no matching sources" warnings as a failure or remaining risk. The source RPM is often unpublished; the lockfile is still valid.
- Lowering `go.mod` `toolchain` (or `go`) to match an older UBI Go toolset image. Keep the newer pin.
- Bumping the `go` directive on a `release-*` branch to match a newer go-toolset image. Raise `toolchain` there, within the branch's Go line; the `go` directive is frozen at branch cut.
- Bumping the `toolchain` directive (or the `go` directive) past the branch's Go line — the newer of the `constraints.go` pin in `.github/renovate.json` and the `go` directive — on a `release-*` branch, even to match a newer go-toolset image. Hermeto resolves with the pinned go line (RHIDP-18915); leave the line and report the gap.
- Bumping `go` on `main` without `.github/renovate.json` `constraints.go` in the same commit. The pin must equal the directive's major.minor (go-version-policy.md TL;DR).
- Committing a `go.mod` edit without `go mod tidy`, or leaving `go.sum` out of that commit.
- Bumping `helm_version` to helm v4, or "simplifying" the get.helm.sh pin back to an `ocp-tools` RPM repo. The layered repos are mutable and retire per OCP version; the pin exists because of RHDHBUGS-4139.
- Bumping `helm_version` on one branch or one repo only, leaving chart releases and plugin-catalog builders on different helm versions.
- Copying plugin-catalog `.nvm/` headers while leaving `builder.Containerfile` FROM on an older UBI Node tag, or leaving a stale `node-v*` in `konflux.additional-tags`.
- Returning from a catalog update after `builder.Containerfile` changed but before that file is committed. The next branch checkout then aborts, and weekly never opens a GitLab MR. Push the Containerfile even when Node header resolution fails.
- Setting catalog headers from the UBI image `node --version` when `builder.Containerfile` `dnf`-installs a newer `nodejs` RPM before the headers `RUN`. That is the 1.10 failure mode: image v24.19.0, module RPM 24.21.0, missing `node-v24.21.0-headers.tar.gz`.
- Copying an older rhdh `.nvm/` onto a catalog builder whose `dnf` nodejs RPM is newer.
- Handing catalog FROM / overlays `versions.json` to `/rhdh-konflux-tasks`. That skill invokes this one; it does not pin those files.
- Claiming Node headers / `.nvmrc` are done while plugin-catalog still advertises an old `node-v*` in `konflux.additional-tags`. Name the catalog (and overlays) checkout outcome or that it was out of scope.
- Leaving builder PipelineRun `BASE_IMAGES` on an older tag after `builder.Containerfile` FROM moved, or incrementing `release` when that Containerfile did not change.

## Additional resources

- Per-repo notes: [repos.md](../references/repos.md)
