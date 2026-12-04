# GitLab runner rebuild workflow

The implementation lives in the rhdh repo as
`build/ci/refresh-runner-image.sh` (RHIDP-19863) — one script with a CI mode
and a human mode. The **primary path is CI**: the `runner-image-refresh` job
in rhdh's weekly-maintenance pipeline runs right after
`automerge-plugin-catalog-mrs`, polls quay for the builder `X.Y-N` that the
merged `builder.Containerfile` declares (Konflux publishes it 5–25 min after
merge; the tag can appear before the run's remaining tests finish), rebuilds
the runner, pushes the `X.Y-<yyyymmdd-hhmm>` / `X.Y-yarn4-node24` / `X.Y`
tags, and re-pins `.gitlab-ci.yml` in rhdh **and** rhdh-plugin-catalog as
rhdh-bot. The drift gate (`build/ci/check-runner-image-digest.sh`, RHIDP-18753)
in every pipeline fails loudly when a pin lags the newest published runner.

A manual run is **break-glass**: run it when the CI job is red.

## Prerequisites

- `podman`, `skopeo`, `jq`, `git`, a `quay.io` login with push rights to
  `rhdh/gitlab-runner`, and SSH access to `gitlab.cee.redhat.com`
- Nothing else: the script derives the stream version from the pinned image
  line and the rhel9/rhel10 builder repo from the branch name
  (`rhdh-1.Y-rhel-9` → `plugin-catalog-builder-rhel9`)

## Run

Execute [scripts/rebuildGitlabRunner.sh](../scripts/rebuildGitlabRunner.sh);
do not reimplement. It is a thin wrapper: it clones `rhidp/rhdh` at the
stream branch over SSH (caching the clone under
`~/.cache/rhdh-runner-refresh/`) and execs the repo script in human mode.

```bash
SKILL=/path/to/installed/rhdh-base-images

# see the pin, tags and re-pin plan without touching anything
"${SKILL}/scripts/rebuildGitlabRunner.sh" -b main --dry-run

# real run: build + push 3 tags, re-pin both repos on
# chore/automated-bump-gitlab-runner-<tag> branches
"${SKILL}/scripts/rebuildGitlabRunner.sh" -b main --push

# build from a specific published builder tag, skipping the publish wait
"${SKILL}/scripts/rebuildGitlabRunner.sh" -b release-2.1 --builder-tag 2.1-12 --push
```

Run from your own rhdh checkout instead of the wrapper when you prefer:
check out the stream branch (clean tree) and run
`./build/ci/refresh-runner-image.sh --push` from it. The catalog comes from
a sibling `rhdh-plugin-catalog*` checkout on the same branch, or an SSH
clone. `--catalog /path` overrides the sibling lookup.

Human mode never pushes to the stream branch: the re-pin commits land on
`chore/automated-bump-gitlab-runner-<dated-tag>` branches in both repos —
the `chore/automated-bump-*` prefix is what `create-pr-mr.sh` auto-merges
for bot accounts — and the MR-open URLs are printed. Commits are made as
`rhdh-bot <rhdh-bot@redhat.com>` so the DCO signoff and MR author stay the
bot's, same as the CI job. Without `--push` everything stays local in the
clone (re-running keeps un-pushed work; the wrapper reuses its cache).

## Land the changes

Open both MRs (or hand them to `/rhdh-pr-mr`) from the printed
`merge_requests/new?...` URLs. Both repos, same session, no exceptions:
every stream must end with rhdh *and* rhdh-plugin-catalog pinned to the same
dated tag — the 2.2 stream once ran a stale catalog runner for a day after
only the rhdh side was re-pinned. The drift gate enforces this transitively:
each repo's pipeline fails until its pin equals the newest published runner.

Dated tags carry `quay.expires-after=150d`, so a stream that stops
rebuilding for months needs its pin refreshed or the tag un-expired in Quay.

## Verify

After both MRs merge, the merge-push pipelines run on the new image and the
drift gates go green. For a catalog-render-affecting change, look for
`opm alpha render-template` completing in the next `sync-midstream` job
trace.

## Completion

The run is complete when the dated runner tag exists on
`quay.io/rhdh/gitlab-runner`, both `.gitlab-ci.yml` files pin it, both MRs
are merged, and a post-merge pipeline on the stream branch ran on the new
image. Report the builder `X.Y-N@sha256` used, the dated runner tag, both MR
URLs, and the verifying pipeline or job URL. When the CI job did the work,
its job log carries the same report — a manual run only needs the same facts
restated.
