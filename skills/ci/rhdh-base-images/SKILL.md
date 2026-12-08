---
name: rhdh-base-images
description: >-
  Use for weekly RHDH base-image maintenance — UBI/RHEL bumps, RPM lockfiles,
  Node headers, Go toolchain, catalog and gitlab-runner pins. Do NOT use for
  plugin dependency bumps or Backstage upgrades.
compatibility: "bash, jq, skopeo, curl, git, python3; podman or docker for toolchain detection; gh or glab for PR/MR creation."
allowed-tools: "Bash, Read, Grep, Glob, Edit, Write"
metadata:
  author: rhdh-bot
  tags: [ci, base-images, dependencies, rpm-lockfile, node-headers, go-toolchain]
---

# RHDH base images

## Purpose

Keep the Red Hat Developer Hub repositories' builder images and generated
pins in lockstep: `FROM` tags, `rpms.lock.yaml`, Node headers
(`node-v*-headers.tar.gz`), `go.mod` toolchain lines, plugin-catalog builder
pins, overlays `versions.json` `node`, and the `gitlab-runner` image — so a
base-image bump lands as one reviewable PR per branch instead of staggered
bot PRs. Scope: rhdh, rhdh-operator, rhdh-must-gather, rhdh-plugin-catalog
(GitLab), and rhdh-plugin-export-overlays.

Use the bundled scripts instead of reconstructing their repository-specific logic.

Repository checkouts are explicit inputs the user names. This skill never
discovers another skill's paths.

## Instructions

Load `references/update-base-images.md` before any run; it owns the procedure
and the rules. Then invoke the orchestrator with the named checkouts (run
scripts through your harness's `run_script()` / Bash tool, never by pasting
their internals into the conversation):

```bash
scripts/base-images-and-rpms.sh -b <main|release-X.Y> [--push|--dry-run] \
  --rhdh <dir> --operator <dir> [--must-gather <dir>] [--catalog <dir>] ...
```

- Read-only scans use `--analyze` (via `scripts/analyze-base-images.sh`).
- Every external write follows `/mutation-gate`: the run's operations are
  stated and approved before `--push` executes them.
- A run reports per repository: every `FROM` image with its current and latest
  tag, UBI minor skew within a file, Node or Go toolchain drift, the registries
  and branches it read, and anything it could not read.

### Scripts

| Script | Purpose |
|---|---|
| `scripts/base-images-and-rpms.sh` | Orchestrator: analyze or update base images, RPM lockfiles, Node headers, Go toolchain, catalog pins, overlays node |
| `scripts/analyze-base-images.sh` | Read-only current/latest image scan behind `--analyze` |
| `scripts/rebuildGitlabRunner.sh` | Rebuild `quay.io/rhdh/gitlab-runner` from the newest published catalog builder and re-pin `.gitlab-ci.yml` in both repos |

## Prerequisites

- Tools from `compatibility` above on PATH (`bash`, `jq`, `skopeo`, `curl`,
  `git`, `python3`; `podman` or `docker` for toolchain detection; `gh` or
  `glab` for PR/MR creation).
- Named checkouts of the in-scope repositories at the branch being updated.
- `registry.redhat.io` login before base image updates; the GitLab catalog
  checkout needs a `gitlab.cee.redhat.com` SSH remote.

## Limitations

- Builds nothing: Konflux/GitHub Actions verify the pushed branches; this
  skill only reads images and pushes bot branches.
- Never pushes to protected branches — only to its own `chore/automated-*`
  PR/MR branches (see `/mutation-gate`).
- `go.mod` bumps derive from the go-toolset image on `main` (the Renovate
  `constraints.go` pin follows the `go` directive); the `.y` value never
  moves on a `release-*` branch, where the `toolchain` directive is the only
  `go.mod` line touched (see the Go invariants below).
- The operator `go` directive and `godebug`/pin move on `main` only.

## Route

| Intent | Load or run |
|---|---|
| Read-only current/latest image scan | `references/update-base-images.md`, then `scripts/base-images-and-rpms.sh --analyze ...` |
| Explain repository rules | `references/repos.md` |
| Preview an update | `references/update-base-images.md`, then `scripts/base-images-and-rpms.sh --dry-run ...` |
| Update images, lockfiles, Node headers, catalog builder, overlays node, Go toolchain, or the helm_version pin | `references/update-base-images.md` |
| Rebuild the GitLab runner image after a catalog builder bump merged and published, and re-pin `.gitlab-ci.yml` in rhdh + rhdh-plugin-catalog | `references/gitlab-runner-rebuild.md` |

A scan reports, per repository: every `FROM` image with its current and latest
tag, UBI minor skew within a file, Node or Go toolchain drift, the registries and
branches it read, and anything it could not read.

## Writing rules

Any checkout, branch, file edit, dependency install, commit, push, or PR is a
write. Run read-only discovery or `--dry-run` first, then follow
`/mutation-gate`: state each operation with its target repository and branch
(`rhdh:release-1.10`), the exact command, the change it will land, and what
happens to the remaining operations if it fails; get approval for that stated
set; execute; then report every operation as completed, failed, or skipped, with
the resources it changed and the risks that remain.

Installing `rpm-lockfile-prototype`, logging into registries, using `--push`, and
opening PRs are each their own operation. Never push directly to a protected
branch: the default is local commits only, and the one sanctioned push target is
the bundled script's own open `chore/automated-*` PR branches, which it pushes
by design. Verify the branch exists and the working tree is clean before writing.

When the user asks to push and open a PR/MR after approval, invoke `/rhdh-pr-mr`
by name (or its `create-pr-mr.sh`) instead of hand-rolling `gh pr create` /
`glab mr create`. Pass `--issue` when a Jira key is already known; omit it to
skip linking. Midstream `updateBaseImages.sh` still uses distgit `createPR.sh`
until that path is migrated.

## Repository invariants

Each rule below lives here exactly once; the workflows carry the procedure, and
`references/repos.md` carries repo facts (clone URLs, branches, file paths,
markers).

- Accepted branch selectors are `main` or `release-*`; map them to the documented
  GitLab scripts branch in `references/repos.md` (catalog: `release-1.Y` →
  `rhdh-1.Y-rhel-9`, `release-2.Y` → `release-2.Y`, `main` → `main`).
- Keep base-image UBI minors aligned with RPM repository URLs.
- **OpenShift 4.y cap** — one rule, three surfaces: before regenerating
  `rpms.lock.yaml`, bump the OpenShift clients `N-el9-beta` `baseurl` values and
  matching `rhocp-N-for-rhel-9-$basearch-rpms` repoids in `rpms.in.yaml` — and,
  when a plugin-catalog checkout is in the run, the `/rhocp/4.N/` path segments
  in `builder.Containerfile` — to the latest **released** 4.y stream that still
  exists on mirror.openshift.com. Released 4.y names come from the product life
  cycle API linked from
  https://access.redhat.com/support/policy/updates/openshift#dates. Never move
  to an unreleased directory such as `4.23-el9-beta` or `5.1-el9-beta` — those
  RPMs are signed with a key UBI 9 microdnf cannot verify, and a vanished
  directory is a hermeto FetchError on `openshift-clients`. If the life cycle
  fetch fails, or no released 4.y directory is on the mirror, leave the file
  unchanged (skip when the file has no such repo). UBI 10 / RHDH 2.y images do
  not use that repo. These files no longer carry `ocp-tools` URLs — helm is
  pinned from get.helm.sh; leave one unchanged if it appears on an un-migrated
  branch.
- **helm is a pinned upstream binary, not an RPM.** rhdh
  `build/helm/prepare.sh` (`helm_version=`, every active branch) and
  plugin-catalog `builder.Containerfile` (`ENV helm_version=`, per branch)
  install from get.helm.sh and must stay on the same version. When a checkout
  carrying either file is in the run, bump both to the latest helm **v3** in the
  same PR as the other updates; never bump to helm v4 and never move helm back
  to an RPM repo — the ocp-tools layered repos are mutable and retire with each
  OCP version, which is how RHDHBUGS-4139 broke the chart publish step. `oc`
  stays on `rhocp/4.N`; podman resolves from the base image's appstream; neither
  moves with a helm bump. Procedure: `references/update-base-images.md` →
  helm_version pin.
- **Catalog builder release bump:** when `builder.Containerfile` changes in a
  run, increment its `release="N"` label and the matching `X.Y-N` token in
  `konflux.additional-tags` once (`release="3"` / `2.2-3` become `release="4"`
  / `2.2-4`), and set `BASE_IMAGES` on every
  `.tekton/plugin-catalog-builder*.yaml` `build-source-image` task to that
  file's `FROM` (insert the param when missing). Leave `version=`,
  `rhdh.version=`, and `node-v*` to the node-header rewrite. Do not bump
  `release` when the Containerfile is unchanged.
- When the RPM Containerfile uses `dnf`/`microdnf install --installroot`
  (operator empty rootfs), regenerate the lockfile with
  `rpm-lockfile-prototype --bare` so the full closure (glibc, coreutils, bash)
  is locked. Do not pass `-f`: that loads the UBI rpmdb and omits those
  packages, and hermetic `dnf install --installroot` then fails with
  `nothing provides`. Layered installs onto the base image still use `-f`. If
  the solve fails (`nothing provides`, `conflicting requests`), restore
  `rpms.lock.yaml` / `rpms.in.yaml` and do not push.
- **Node headers follow the builder's Node** (procedure:
  `references/update-base-images.md` → Node headers). Update rhdh `.nvm/` when
  the builder image changes Node; pin the catalog `builder.Containerfile` FROM
  to the same UBI Node `tag@sha256`, rewrite its `NODE_VERSION=` ENV to that
  same version — the builder fails its build early when the pin disagrees with
  the image's nodejs ("Base image includes nodejs X but we need Y"), so a stale
  pin breaks every later MR that touches the file — keep
  `konflux.additional-tags` `node-v*` equal to the catalog `.nvmrc`, and set
  overlays `versions.json` `node` to the rhdh `.nvmrc`. Catalog headers follow
  the Node that Containerfile will run: the image `node --version`, or the newer
  `nodejs` RPM when the file `dnf`-installs nodejs before the headers `RUN`;
  never copy an older rhdh `.nvm/` over that. Catalog has no `rpms.lock.yaml`;
  do not `[skip-build]` the catalog builder commit.
- **Go versioning** — full rules in `references/update-base-images.md` → Go
  toolchain; the authoritative policy is
  [rhdh-operator `docs/go-version-policy.md#tldr`](https://github.com/redhat-developer/rhdh-operator/blob/main/docs/go-version-policy.md#tldr).
  Scope: rhdh-operator `main` + `release-*`, rhdh-must-gather `main` +
  `release-2.*` (must-gather `release-1.*` has no Go module). On `main` the
  go-toolset image is the source of truth and everything else is derived from
  it: `go`, `toolchain`, `godebug`, and the `constraints.go` pin in
  `.github/renovate.json` move together in one commit. The pin only tells
  Renovate which Go binary runs `go mod tidy`, so it is aligned on the `go`
  directive — never the reverse: a stale pin is raised to the directive, and
  a directive is never repaired down to the pin. On a `release-*` branch the
  `toolchain` directive is the only `go.mod` line the skill touches, aligned
  on the go-toolset image within the branch's frozen Go line (the newer of
  the pin and the `go` directive); `go`, `godebug`, or pin changes there need
  human case-by-case review. Never lower either to match an
  older **image**; a newer pin already
  present (for example from Renovate) is valid — leave it. After every edit,
  run `go mod tidy` with the Go from the go-toolset image that builds the
  branch, and commit `go.mod` + `go.sum` together (plus
  `.github/renovate.json` when the pin moved).
- Exclude RHDH `e2e-tests/` and `.ci/` from image scans.
- **GitLab runner ripple:** after a catalog builder bump merges and Konflux
  publishes `X.Y-N`, rebuild `quay.io/rhdh/gitlab-runner` from it and pin
  `.gitlab-ci.yml` in **both** rhdh and rhdh-plugin-catalog to the **dated**
  tag (`X.Y-<yyyymmdd-hhmm>`), never the mutable `X.Y`; land both MRs together.
  Full workflow and the why (runner pods' `IfNotPresent` keeps serving stale
  node caches for days, RHIDP-19218): `references/gitlab-runner-rebuild.md`.
- Ignore `rpm-lockfile-prototype` lines matching `No sources found for` or
  "no matching sources". Those source RPMs are often unpublished; the binary
  lockfile is still valid. Do not report them as unread, failed, or remaining
  risks.

## Examples

- `scripts/base-images-and-rpms.sh --analyze -w ~/RHDH/DH/1/rhdh` — read-only
  report of every `FROM` image, its latest tag, and UBI skew.
- `scripts/base-images-and-rpms.sh -b main --push --rhdh ~/RHDH/DH/1/rhdh
  --operator ~/RHDH/DH/1/rhdh-operator` — full maintenance run on `main`:
  base images, RPM lockfiles, Node headers, `go.mod`, catalog builder pins.
- `scripts/base-images-and-rpms.sh -b release-2.1 --dry-run --rhdh …` — preview
  what a release-branch run would change, pushing nothing.

## Troubleshooting

- **`rpm-lockfile-prototype` fails with `No sources found for …` on
  `kernel-headers` or `efi-srpm-macros`** — warning noise from UBI repos with
  no matching source RPM; the run filters it and continues. Real failures say
  `error: dnf transaction failed` and stop that component only.
- **`go mod tidy` fails on the runner (`proxy.golang.org` stream errors)** — the
  script retries three times; if it still fails it restores `go.mod`/`go.sum`
  and records the component as failed instead of pushing an untidied module
  (RHIDP-18915).
- **Version probes fail on the runner pods (`crun`, `/dev/net/tun`, read-only
  cgroup fs)** — the probes read the image config via `skopeo` and run with
  the host-network and disabled-cgroups workarounds (see the scripts); no
  container start is required
  (RHIDP-18915).
- **A weekly PR/MR bumps nothing but a date** — this is fixed: the
  `.nvm/releases/README.adoc` version line is dateless; see the Node-headers
  rule in `references/update-base-images.md`.
- **`git push` rejected as non-fast-forward on a `chore/automated-*` branch** —
  a previous run pushed the same bot branch against an older base; the script
  replaces the tip with `--force-with-lease` on that ref only, never rewriting
  reviewed branches.

## Completion

An analysis is complete when every repository in scope is named with its current
and latest tag, UBI skew and toolchain drift are stated or stated as none, and
every registry, lockfile, or branch the scan could not read is named as unread
instead of reported as current. Filtered `No sources found for` /
"no matching sources" lines are not unread and are omitted from the report.

An update is complete when the target branch was verified to exist against a
clean working tree before any edit, every approved operation has been reported by
target and outcome, and the push and PR state is stated explicitly — including
"not pushed" when the default local behavior was kept. A run that left any
component unresolved (RPM lock, node headers, go.mod, overlays `versions.json`)
exits non-zero and reports each one, so callers do not open or keep a PR whose
base-image bump has no matching lock or headers; pass `--status-file PATH` to
have those failures appended as `kind|branch|component|fail|detail`, which
`weekly-maintenance.sh` uses to autoclose incomplete PRs (RHIDP-18915). Per
changed component, report:

- Node headers / `.nvmrc`: the catalog FROM old→new and the overlays
  `versions.json` `node` value (or that those checkouts were not in scope). The
  full checklist — `NODE_VERSION=` ENV, `node-v*` token, the dateless README
  rule — lives in `references/update-base-images.md` → Node headers.
- Catalog builder Containerfile: the `release` old→new, and that builder
  PipelineRun `BASE_IMAGES` matches that file's `FROM`.
- `helm_version`: the pin old→new for each file that moved (or that no in-scope
  checkout carried a helm pin).
- `go.mod`: the `toolchain` old→new per branch, that the `go` directive did not
  move on any `release-*` branch, `godebug` old→new on `main`, and that
  `go mod tidy` was clean (no further `go.mod` / `go.sum` change when re-run).

A runner rebuild is complete when the dated tag exists on quay, both
`.gitlab-ci.yml` files pin it, both MRs are merged, and a post-merge pipeline
ran on the new image.

Another skill invokes `/rhdh-base-images` by name and uses what it reports; it
never reaches for these script paths. `/rhdh-konflux-tasks` does this during a
stream Konflux bump so Node headers match the builder image; it passes named
checkouts and a `main` or `release-*` selector.
