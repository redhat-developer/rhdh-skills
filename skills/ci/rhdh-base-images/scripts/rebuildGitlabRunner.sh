#!/usr/bin/env bash
#
# Thin wrapper: the gitlab-runner rebuild implementation lives in the rhdh
# repo (RHIDP-19863) as build/ci/refresh-runner-image.sh — one script, run
# both by the runner-image-refresh CI job in the weekly-maintenance pipeline
# and by a human. This wrapper keeps the /rhdh-base-images entry point
# working while carrying no logic of its own: it clones rhidp/rhdh at the
# stream branch over SSH (reusing a cached clone) and execs that script in
# its human mode.
#
# Manual runs are the break-glass path: when the CI job works, the weekly
# pipeline rebuilds the runner and re-pins .gitlab-ci.yml in rhdh and
# rhdh-plugin-catalog with no human involved. Run this only when that job
# is red.
#
# Usage: rebuildGitlabRunner.sh -b BRANCH [flags passed to the repo script]
#   -b, --branch     stream branch: main, release-2.Y or rhdh-1.Y-rhel-9
#                    (the branch selects the rhel9/rhel10 builder repo)
#   --push           land the re-pins on chore/automated-bump-gitlab-runner-*
#                    branches (the prefix create-pr-mr.sh auto-merges for
#                    bot accounts) and print the MR-open URLs
#   --dry-run        print the operations without building, pushing or
#                    committing
#   --builder-tag    build from this published X.Y-N (skips the publish wait)
#   --catalog        use this rhdh-plugin-catalog checkout instead of a
#                    sibling of the clone / an SSH clone
#
# Flags the pre-wrapper script accepted are gone; the repo script derives
# everything from the checkout and the pinned image line:
#   --rhdh / --catalog paths  -> the wrapper supplies the rhdh checkout
#   --version, --builder-repo -> derived from the branch and the pin
#   --expires                 -> fixed at 150d in the repo script
#   --no-open                 -> nothing opens a browser anymore

set -euo pipefail

die() { printf '[ERROR] %s\n' "$*" >&2; exit 2; }

STREAM=""
PASSTHROUGH=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        -b|--branch) STREAM="$2"; shift 1 ;;
        --push|--dry-run) PASSTHROUGH+=("$1") ;;
        --builder-tag|--catalog)
            [[ $# -ge 2 ]] || die "$1 needs a value"
            PASSTHROUGH+=("$1" "$2"); shift 1 ;;
        --rhdh|--version|--builder-repo|--expires|--no-open)
            die "$1 was removed; the repo script derives it — see --help" ;;
        -h|--help) sed -n 's/^# \{0,1\}//p' "$0" | sed -n '/^Usage:/,/^$/p'; exit 0 ;;
        *) die "unknown parameter: $1" ;;
    esac
    shift 1
done
[[ -n "${STREAM}" ]] || die "-b main|release-2.Y|rhdh-1.Y-rhel-9 is required"

HOST="gitlab.cee.redhat.com"
CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/rhdh-runner-refresh"
CLONE_DIR="${CACHE_DIR}/rhdh"

# Reuse a cached clone so un-pushed work survives between runs; reset it to
# the branch tip so the script's clean-tree check always passes.
mkdir -p "${CACHE_DIR}"
if [[ -d "${CLONE_DIR}/.git" ]]; then
    git -C "${CLONE_DIR}" fetch -q origin "${STREAM}" \
        || die "cannot fetch rhidp/rhdh ${STREAM} (SSH access to ${HOST} required)"
    git -C "${CLONE_DIR}" checkout -q "${STREAM}" 2>/dev/null \
        || git -C "${CLONE_DIR}" checkout -q -b "${STREAM}" "origin/${STREAM}"
    git -C "${CLONE_DIR}" reset -q --hard "origin/${STREAM}"
else
    git clone -q --depth 1 -b "${STREAM}" "git@${HOST}:rhidp/rhdh.git" "${CLONE_DIR}" \
        || die "cannot clone rhidp/rhdh ${STREAM} (SSH access to ${HOST} required)"
fi

[[ -f "${CLONE_DIR}/build/ci/refresh-runner-image.sh" ]] \
    || die "${CLONE_DIR}/build/ci/refresh-runner-image.sh not found — is ${STREAM} old enough to predate it? Use the pre-wrapper instructions in the rhdh-base-images git history."

exec bash "${CLONE_DIR}/build/ci/refresh-runner-image.sh" -b "${STREAM}" ${PASSTHROUGH[@]+"${PASSTHROUGH[@]}"}
