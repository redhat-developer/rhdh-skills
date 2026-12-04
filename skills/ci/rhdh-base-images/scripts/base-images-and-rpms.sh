#!/usr/bin/env bash
#
# Update base images and RPM lockfiles in RHDH upstream GitHub repos.
# See the local rhdh-base-images SKILL.md.
#
# SPDX-License-Identifier: EPL-2.0

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)

BRANCH=""
UPDATE_BASE_IMAGES_SCRIPT=""
RPM_LOCKFILE_PROTOTYPE=""
REPO_DIRS=()
SKIP_BASE=0
SKIP_RPM=0
DRY_RUN=0
ANALYZE=0
ALLOW_DIRTY=0
CATALOG_BRANCH_FOR=""
BASE_IMAGE_ARGS=(--pr --no-push)
STATUS_FILE=""
FAILURES=0
CURRENT_KIND=""

GITLAB_SCRIPTS_BASE="https://gitlab.cee.redhat.com/rhidp/rhdh/-/raw"
CACHE_DIR="${XDG_CACHE_HOME:-${HOME}/.cache}/base-images-and-rpms"

usage() {
    cat <<'EOF'
Update base images, RPM lockfiles, Node headers, plugin-catalog builder pins,
and overlays versions.json node in the RHDH GitHub/GitLab checkouts.

Usage:
  base-images-and-rpms.sh -b BRANCH [OPTIONS] [REPO_DIR ...]
  base-images-and-rpms.sh --analyze [OPTIONS] [REPO_DIR ...]

Required (update mode):
  -b, --branch BRANCH       Branch to update: main or release-* (e.g. release-1.10)

Optional paths (fetch/install when omitted):
  --update-base-images-script PATH   Path to updateBaseImages.sh (needs createPR.sh alongside)
  --rpm-lockfile-prototype PATH      Path to rpm-lockfile-prototype binary
  --status-file PATH        Append `kind|branch|component|fail|detail` lines for
                            component failures (exit code is 1 when any fail)

Repo selection (default: all three under --parent-dir, or current directory if it matches one repo):
  --parent-dir PATH         Directory containing local clones (e.g. ~/RHDH/)
  REPO_DIR ...              One or more repo checkouts to update

Workflow:
  --analyze                 Read-only scan (current vs latest tags, UBI skew); no -b required
  --catalog-branch-for B    Print plugin-catalog git branch for GitHub selector B and exit
  --skip-base               Skip updateBaseImages.sh
  --skip-rpm                Skip rpm-lockfile-prototype
  --dirty                   Pass --dirty to updateBaseImages.sh
  --push                    Allow updateBaseImages.sh to push (default: --pr --no-push)
  --no-pr                   Attempt direct push instead of opening a PR
  --dry-run                 Print actions without changing files

Examples:
  base-images-and-rpms.sh --analyze --parent-dir ~/RHDH
  base-images-and-rpms.sh --catalog-branch-for release-1.10
  base-images-and-rpms.sh -b release-1.10 --parent-dir ~/RHDH/
  base-images-and-rpms.sh -b main \
    --update-base-images-script ~/src/rhdh/build/scripts/updateBaseImages.sh \
    ~/RHDH/rhdh ~/RHDH/rhdh-operator ~/RHDH/rhdh-must-gather \
    ~/RHDH/rhdh-plugin-catalog ~/RHDH/rhdh-plugin-export-overlays
EOF
}

die() {
    echo "[ERROR] $*" >&2
    exit 1
}

log() {
    echo "[INFO] $*" >&2
}

warn() {
    echo "[WARN] $*" >&2
}

# Record a component failure (RHIDP-18915): count it for the final exit code and,
# when the caller passed --status-file, append a pipe-delimited line
# `kind|branch|component|fail|detail` the caller can use to autoclose
# incomplete PRs (base-image bump without matching RPM lock / node headers).
status_fail() {
    # status_fail <repo_kind> <branch> <component> <detail>
    FAILURES=$((FAILURES + 1))
    warn "$4 ($3 failed for $1 @ $2)"
    [[ -n "${STATUS_FILE}" ]] || return 0
    printf '%s|%s|%s|fail|%s\n' "$1" "$2" "$3" "$4" >> "${STATUS_FILE}"
}

SKILL_MD_URL="https://github.com/redhat-developer/rhdh-skills/blob/main/skills/ci/rhdh-base-images/SKILL.md"

# Default bot PR body for skill-driven updates (agent or CI). Callers may
# pre-set CREATE_PR_BODY to override; weekly leaves it unset and comments
# GitLab provenance separately.
default_create_pr_body() {
    local branch="${1:-main}"
    cat <<EOF
## Summary

Automated base-image maintenance for branch \`${branch}\`.

This PR was opened by the **rhdh-base-images** skill
(\`base-images-and-rpms.sh\`), a **governed, AI-assisted automation pipeline**
that keeps UBI \`FROM\` bumps in lockstep with \`rpms.lock.yaml\`, Node headers
(\`.nvmrc\` / \`node-v*-headers.tar.gz\`), operator \`go.mod\` \`toolchain\` (main),
must-gather \`go.mod\` \`toolchain\` (main and \`release-2.*\`; the \`go\` directive
stays frozen on release branches),
plugin-catalog builder pins, and overlays \`versions.json\` \`node\` when those
checkouts are in scope.

## Agentic SDLC

This change is part of an **agentic SDLC** path for platform hygiene: an
**AI coding skill** (\`rhdh-base-images\`) encodes the playbook that humans
previously ran by hand, so dependency drift (base image → RPM → Node/Go) is
closed in **one automergeable PR** instead of staggered bot PRs. The skill is
reviewed and executed with explicit checkouts — **governed, AI-assisted
automation** that augments the software delivery lifecycle with repeatable,
auditable automation rather than replacing human merge judgment
(\`lgtm\` / \`approved\` still apply).

See the skill README: ${SKILL_MD_URL}
EOF
}

ensure_create_pr_body() {
    local branch="${1:-main}"
    if [[ -z "${CREATE_PR_BODY:-}" ]]; then
        CREATE_PR_BODY=$(default_create_pr_body "${branch}")
        export CREATE_PR_BODY
    fi
}

validate_branch() {
    local branch="$1"
    if [[ "${branch}" == "main" ]] || [[ "${branch}" =~ ^release-.+ ]]; then
        return 0
    fi
    die "Invalid branch '${branch}'. Expected main or release-*"
}

scripts_branch_for() {
    local branch="$1"
    if [[ "${branch}" =~ ^release-(1\..+)$ ]]; then
        echo "rhdh-${BASH_REMATCH[1]}-rhel-9"
    else
        echo "${branch}"
    fi
}

is_git_checkout() {
    [[ -e "$1/.git" ]]
}

# GitHub -b selector → plugin-catalog GitLab branch.
# 1.Y uses rhdh-1.Y-rhel-N; 2.Y+ uses the same release-X.Y name as GitHub.
catalog_git_branch_for() {
    local branch="$1"
    if [[ "${branch}" == "main" ]]; then
        echo "main"
    elif [[ "${branch}" =~ ^release-(1\.[0-9]+)$ ]]; then
        echo "rhdh-${BASH_REMATCH[1]}-rhel-9"
    elif [[ "${branch}" =~ ^release- ]]; then
        echo "${branch}"
    else
        die "No plugin-catalog branch mapping for ${branch}"
    fi
}

detect_repo_kind() {
    local repo_dir="$1"
    if [[ -f "${repo_dir}/go.mod" ]] \
        && grep -q '^module github.com/redhat-developer/rhdh-operator' "${repo_dir}/go.mod" 2>/dev/null; then
        echo "rhdh-operator"
    elif [[ -f "${repo_dir}/build/containerfiles/builder.Containerfile" && -f "${repo_dir}/.nvmrc" ]] \
        && { [[ -f "${repo_dir}/.tekton/updatePLRs.sh" ]] \
            || [[ -f "${repo_dir}/.tekton/generatePipelineRunsForPlugins.sh" ]]; }; then
        echo "rhdh-plugin-catalog"
    elif [[ -f "${repo_dir}/versions.json" ]] \
        && { [[ -d "${repo_dir}/workspaces" ]] || [[ -d "${repo_dir}/catalog-entities" ]]; } \
        && grep -q '"node"' "${repo_dir}/versions.json" 2>/dev/null; then
        echo "rhdh-plugin-export-overlays"
    elif [[ -f "${repo_dir}/rpms.in.yaml" ]] && [[ -f "${repo_dir}/package.json" ]]; then
        echo "rhdh"
    elif must_gather_marker_present "${repo_dir}" "${BRANCH:-}"; then
        echo "rhdh-must-gather"
    else
        echo "unknown"
    fi
}

# cmd/gather/ on main and release-2.*; collection-scripts/ on release-1.10.
# When the checkout is a git repo, read the target branch tree so detection
# does not depend on whichever branch is currently checked out.
must_gather_marker_present() {
    local repo_dir="$1"
    local branch="$2"
    local marker=""

    if [[ "${branch}" == "main" || "${branch}" == release-2.* ]]; then
        marker="cmd/gather"
    elif [[ "${branch}" == "release-1.10" ]]; then
        marker="collection-scripts"
    else
        return 1
    fi

    if [[ -e "${repo_dir}/.git" ]] \
        && git -C "${repo_dir}" rev-parse --verify --quiet "refs/remotes/origin/${branch}" >/dev/null; then
        git -C "${repo_dir}" cat-file -e "origin/${branch}:${marker}" 2>/dev/null
        return
    fi
    if [[ -e "${repo_dir}/.git" ]] \
        && git -C "${repo_dir}" rev-parse --verify --quiet "refs/heads/${branch}" >/dev/null; then
        git -C "${repo_dir}" cat-file -e "${branch}:${marker}" 2>/dev/null
        return
    fi
    [[ -d "${repo_dir}/${marker}" ]]
}

rhdh_nodejs_containerfile() {
    local repo_dir="$1"
    if [[ -f "${repo_dir}/build/containerfiles/Containerfile" ]]; then
        echo "${repo_dir}/build/containerfiles/Containerfile"
    elif [[ -f "${repo_dir}/docker/Dockerfile" ]]; then
        echo "${repo_dir}/docker/Dockerfile"
    elif [[ -f "${repo_dir}/.rhdh/docker/Dockerfile" ]]; then
        echo "${repo_dir}/.rhdh/docker/Dockerfile"
    elif [[ -f "${repo_dir}/build/containerfiles/builder.Containerfile" ]]; then
        echo "${repo_dir}/build/containerfiles/builder.Containerfile"
    fi
}

# Operator images: release-1.* still uses .rhdh/docker/Dockerfile.
# main, release-2.*, and later use root Dockerfile (or Containerfile).
operator_dockerfile_rel() {
    local repo_dir="$1"
    local branch="${2:-}"
    if [[ "${branch}" == release-1.* || "${branch}" == rhdh-1.* ]]; then
        if [[ -f "${repo_dir}/.rhdh/docker/Dockerfile" ]]; then
            echo ".rhdh/docker/Dockerfile"
            return 0
        fi
    fi
    if [[ -f "${repo_dir}/Dockerfile" ]]; then
        echo "Dockerfile"
    elif [[ -f "${repo_dir}/Containerfile" ]]; then
        echo "Containerfile"
    elif [[ -f "${repo_dir}/.rhdh/docker/Dockerfile" ]]; then
        echo ".rhdh/docker/Dockerfile"
    else
        die "${repo_dir}: no operator Dockerfile (tried Dockerfile, Containerfile, .rhdh/docker/Dockerfile)"
    fi
}

rpm_containerfile_for() {
    local repo_dir="$1"
    local kind="$2"
    local branch="${3:-}"
    case "${kind}" in
        rhdh)
            if [[ -f "${repo_dir}/build/containerfiles/Containerfile" ]]; then
                echo "build/containerfiles/Containerfile"
            elif [[ -f "${repo_dir}/.rhdh/docker/Dockerfile" ]]; then
                echo ".rhdh/docker/Dockerfile"
            else
                die "${repo_dir}: no RPM containerfile found for rhdh"
            fi
            ;;
        rhdh-operator) operator_dockerfile_rel "${repo_dir}" "${branch}" ;;
        rhdh-must-gather) echo "Containerfile" ;;
        rhdh-plugin-catalog | rhdh-plugin-export-overlays)
            die "${repo_dir}: ${kind} has no rpms.lock.yaml"
            ;;
        *) die "Unknown repo kind '${kind}'" ;;
    esac
}

ensure_tools() {
    local tool
    for tool in "$@"; do
        command -v "${tool}" >/dev/null 2>&1 || die "${tool} is required"
    done
}

fetch_gitlab_script() {
    local scripts_branch="$1"
    local script_name="$2"
    local dest_dir="$3"
    local url="${GITLAB_SCRIPTS_BASE}/${scripts_branch}/build/scripts/${script_name}"
    mkdir -p "${dest_dir}"
    if [[ ! -f "${dest_dir}/${script_name}" ]]; then
        log "Downloading ${script_name} from ${scripts_branch}"
        curl -fsSL "${url}" -o "${dest_dir}/${script_name}"
        chmod +x "${dest_dir}/${script_name}"
    fi
}

resolve_update_base_images_script() {
    local scripts_branch="$1"
    if [[ -n "${UPDATE_BASE_IMAGES_SCRIPT}" ]]; then
        [[ -f "${UPDATE_BASE_IMAGES_SCRIPT}" ]] || die "updateBaseImages.sh not found: ${UPDATE_BASE_IMAGES_SCRIPT}"
        [[ -x "${UPDATE_BASE_IMAGES_SCRIPT}" ]] || chmod +x "${UPDATE_BASE_IMAGES_SCRIPT}"
        local script_parent
        script_parent=$(cd "$(dirname "${UPDATE_BASE_IMAGES_SCRIPT}")" && pwd)
        if [[ ! -f "${script_parent}/createPR.sh" ]]; then
            fetch_gitlab_script "${scripts_branch}" "createPR.sh" "${script_parent}"
        fi
        echo "${UPDATE_BASE_IMAGES_SCRIPT}"
        return 0
    fi

    local cached_dir="${CACHE_DIR}/${scripts_branch}"
    fetch_gitlab_script "${scripts_branch}" "getLatestImageTags.sh" "${cached_dir}"
    fetch_gitlab_script "${scripts_branch}" "updateBaseImages.sh" "${cached_dir}"
    fetch_gitlab_script "${scripts_branch}" "createPR.sh" "${cached_dir}"
    echo "${cached_dir}/updateBaseImages.sh"
}

resolve_rpm_lockfile_prototype() {
    if [[ -n "${RPM_LOCKFILE_PROTOTYPE}" ]]; then
        [[ -x "${RPM_LOCKFILE_PROTOTYPE}" ]] || die "rpm-lockfile-prototype is not executable: ${RPM_LOCKFILE_PROTOTYPE}"
        echo "${RPM_LOCKFILE_PROTOTYPE}"
        return 0
    fi
    if [[ -x "${HOME}/.local/bin/rpm-lockfile-prototype" ]]; then
        echo "${HOME}/.local/bin/rpm-lockfile-prototype"
        return 0
    fi
    log "Installing rpm-lockfile-prototype to ${HOME}/.local/bin"
    mkdir -p "${HOME}/.local/bin"
    # Suppress pip's stdout as well: callers capture this function's stdout
    # into RPM_TOOL, and pip's "Collecting …" progress would corrupt the
    # variable into an unexecutable multi-line command name (RHIDP-18915).
    python3 -m pip install --user \
        https://github.com/konflux-ci/rpm-lockfile-prototype/archive/refs/heads/main.zip >/dev/null 2>&1
    [[ -x "${HOME}/.local/bin/rpm-lockfile-prototype" ]] \
        || die "rpm-lockfile-prototype install failed; pass --rpm-lockfile-prototype PATH"
    echo "${HOME}/.local/bin/rpm-lockfile-prototype"
}

discover_repos_in_parent() {
    local parent="$1"
    local candidate kind
    for candidate in \
        "${parent}/1-rhdh" "${parent}/rhdh" \
        "${parent}/1-rhdh-operator" "${parent}/rhdh-operator" \
        "${parent}/1-must-gather" "${parent}/1-rhdh-must-gather" "${parent}/rhdh-must-gather" \
        "${parent}/1-rhdh-plugin-catalog" "${parent}/rhdh-plugin-catalog" \
        "${parent}/1-overlays" "${parent}/rhdh-plugin-export-overlays"; do
        is_git_checkout "${candidate}" || continue
        kind=$(detect_repo_kind "${candidate}")
        [[ "${kind}" != "unknown" ]] || continue
        REPO_DIRS+=("${candidate}")
    done
}

checkout_branch() {
    local repo_dir="$1"
    local branch="$2"
    pushd "${repo_dir}" >/dev/null
    git fetch origin "${branch}" 2>/dev/null || true
    if git show-ref --verify --quiet "refs/remotes/origin/${branch}"; then
        git checkout "${branch}"
        git pull --ff-only origin "${branch}" 2>/dev/null || true
    elif git show-ref --verify --quiet "refs/heads/${branch}"; then
        git checkout "${branch}"
    else
        popd >/dev/null
        die "${repo_dir}: branch ${branch} not found"
    fi
    popd >/dev/null
}

update_base_images() {
    local repo_dir="$1"
    local branch="$2"
    local scripts_branch="$3"
    local update_script="$4"
    local extra=()
    [[ ${ALLOW_DIRTY} -eq 1 ]] && extra+=(--dirty)

    log "Base images: $(basename "${repo_dir}") @ ${branch} (scripts branch ${scripts_branch})"
    if [[ ${DRY_RUN} -eq 1 ]]; then
        echo "  dry-run: ${update_script} -w ${repo_dir} -b ${branch} -sb ${scripts_branch} -maxdepth 5 ${BASE_IMAGE_ARGS[*]} ${extra[*]}"
        return 0
    fi

    pushd "${repo_dir}" >/dev/null
    git config user.name "rhdh-bot" 2>/dev/null || true
    git config user.email "rhdh-bot@redhat.com" 2>/dev/null || true
    popd >/dev/null

    # createPR.sh runs `gh pr view --web` on every createPr() call; updateBaseImages.sh
    # calls createPr once per image bump. Suppress repeated browser opens and show once below.
    GITLAB_PIPELINE=true "${update_script}" -w "${repo_dir}" -b "${branch}" -sb "${scripts_branch}" \
        -maxdepth 5 "${BASE_IMAGE_ARGS[@]}" "${extra[@]}" \
        || warn "updateBaseImages.sh reported no change or failed for ${repo_dir}"

    if [[ " ${BASE_IMAGE_ARGS[*]} " == *" --pr "* ]]; then
        open_automation_pr_in_browser "${repo_dir}" "${branch}"
    fi
}

open_automation_pr_in_browser() {
    local repo_dir="$1"
    local branch="$2"
    local pr_branch

    command -v gh >/dev/null 2>&1 || return 0
    pushd "${repo_dir}" >/dev/null
    pr_branch=$(find_open_base_images_pr_branch "${branch}" || true)
    if [[ -n "${pr_branch}" ]]; then
        log "Opening PR once for ${branch} (${pr_branch})"
        gh pr view "${pr_branch}" --web 2>/dev/null || true
    fi
    popd >/dev/null
}

# rpm-lockfile-prototype logs this when a binary RPM has no matching source RPM
# in repo metadata (common for kernel-headers, efi-srpm-macros). The binary
# lockfile is still valid; never surface those lines to the agent.
filter_rpm_lockfile_source_warnings() {
    grep -viE -- 'no sources found for |no matching sources' || true
}

# Last non-empty line of filtered rpm-lockfile-prototype stderr, flattened to
# one line and safe for the pipe-delimited status file. This is the actual
# error (e.g. a skopeo CalledProcessError), not just "it failed" (RHIDP-18915).
rpm_lockfile_failure_reason() {
    grep -v '^[[:space:]]*$' | tail -n 1 | tr '\n' ' ' | tr -d '|' | cut -c1-200 || true
}

# Product life cycle behind
# https://access.redhat.com/support/policy/updates/openshift#dates
# The #dates section points here; unreleased streams (4.23, 5.1) are absent.
OPENSHIFT_LIFECYCLE_PRODUCTS_URL="https://access.redhat.com/product-life-cycles/api/v1/products?name=Red%20Hat%20OpenShift%20Container%20Platform"

# stdin: lifecycle products JSON. stdout: released 4.N versions, one per line.
# Names like "4.6 EUS" and "3" are ignored. No braces: unit tests extract this
# function by counting '{' and '}'.
released_openshift_4y_versions_from_json() {
    python3 -c 'import json, re, sys
payload = json.load(sys.stdin)
versions = payload["data"][0]["versions"]
minors = []
for item in versions:
    match = re.fullmatch(r"4\.(\d+)", item.get("name", ""))
    if match:
        minors.append(int(match.group(1)))
for minor in sorted(set(minors)):
    print("4.%d" % minor)
'
}

released_openshift_4y_versions() {
    local payload
    payload=$(curl -fsSL "${OPENSHIFT_LIFECYCLE_PRODUCTS_URL}") || return 1
    printf '%s\n' "${payload}" | released_openshift_4y_versions_from_json
}

latest_released_openshift_4y() {
    released_openshift_4y_versions | sort -t. -k1,1n -k2,2n | tail -1
}

# OpenShift clients RPMs are published under rotating N-el9-beta directories
# (4.21-el9-beta 404s once 4.22-el9-beta is the current stream). Parse a directory
# listing; pick the highest N.M-el9-beta token. This does not apply the release
# cap — callers that rewrite repos use latest_released_openshift_el9_beta_stream_from_listing.
latest_openshift_el9_beta_stream_from_listing() {
    grep -oE '[0-9]+\.[0-9]+-el9-beta' | sort -u | sort -t. -k1,1n -k2,2n | tail -1
}

# stdin: mirror directory listing.
# $1: newline-separated released versions (4.22, 4.21, ...).
# stdout: highest N.M-el9-beta whose N.M is released, or nothing.
latest_released_openshift_el9_beta_stream_from_listing() {
    local released_versions="$1"
    local stream ver selected=""
    while IFS= read -r stream; do
        [[ -n "${stream}" ]] || continue
        ver="${stream%-el9-beta}"
        if printf '%s\n' "${released_versions}" | grep -qxF -- "${ver}"; then
            selected="${stream}"
        fi
    done < <(grep -oE '[0-9]+\.[0-9]+-el9-beta' | sort -u | sort -t. -k1,1n -k2,2n || true)
    if [[ -n "${selected}" ]]; then
        printf '%s\n' "${selected}"
    fi
}

latest_openshift_el9_beta_stream() {
    local listing released
    listing=$(curl -fsSL 'https://mirror.openshift.com/pub/openshift-v4/amd64/dependencies/rpms/') || return 1
    released=$(released_openshift_4y_versions) || return 1
    printf '%s\n' "${listing}" | latest_released_openshift_el9_beta_stream_from_listing "${released}"
}

# Rewrite rpms.in.yaml OpenShift clients baseurl and rhocp-N-for-rhel-9 repoids.
bump_openshift_rpm_repos_in_file() {
    local file="$1"
    local new_stream="$2"
    local old_stream old_ver new_ver
    [[ -f "${file}" ]] || return 0
    [[ -n "${new_stream}" ]] || return 0
    new_ver="${new_stream%-el9-beta}"
    while IFS= read -r old_stream; do
        [[ -n "${old_stream}" ]] || continue
        [[ "${old_stream}" != "${new_stream}" ]] || continue
        old_ver="${old_stream%-el9-beta}"
        sed -i \
            -e "s|dependencies/rpms/${old_stream}|dependencies/rpms/${new_stream}|g" \
            -e "s|rhocp-${old_ver}-for-rhel-9-|rhocp-${new_ver}-for-rhel-9-|g" \
            "${file}"
    done < <(grep -oE '[0-9]+\.[0-9]+-el9-beta' "${file}" | sort -u)
}

bump_openshift_rpm_repos() {
    local repo_dir="$1"
    local file="${repo_dir}/rpms.in.yaml"
    local new_stream
    [[ -f "${file}" ]] || return 0
    if ! grep -qE 'dependencies/rpms/[0-9]+\.[0-9]+-el9-beta' "${file}"; then
        log "RPM repos: no OpenShift N-el9-beta URL in ${file}"
        return 0
    fi
    new_stream=$(latest_openshift_el9_beta_stream) || {
        warn "RPM repos: could not resolve a released OpenShift 4.y el9-beta stream; leaving rpms.in.yaml"
        return 0
    }
    if [[ -z "${new_stream}" ]]; then
        warn "RPM repos: no released 4.y el9-beta directory on the mirror; leaving rpms.in.yaml"
        return 0
    fi
    log "RPM repos: latest released OpenShift el9-beta stream is ${new_stream}"
    bump_openshift_rpm_repos_in_file "${file}" "${new_stream}"
}

# Rewrite /rhocp/4.N/ in a Containerfile to a released 4.y. Leaves ocp-tools alone.
bump_rhocp_version_in_file() {
    local file="$1"
    local new_ver="$2"
    [[ -f "${file}" ]] || return 0
    [[ "${new_ver}" =~ ^4\.[0-9]+$ ]] || return 0
    grep -qE '/rhocp/4\.[0-9]+/' "${file}" || return 0
    sed -i -E "s|/rhocp/4\\.[0-9]+/|/rhocp/${new_ver}/|g" "${file}"
}

bump_catalog_builder_rhocp() {
    local catalog_cf="$1"
    local new_ver
    new_ver=$(latest_released_openshift_4y) || {
        warn "plugin-catalog: could not read released OpenShift 4.y versions; leaving rhocp URL"
        return 0
    }
    if [[ -z "${new_ver}" ]]; then
        warn "plugin-catalog: lifecycle API listed no OpenShift 4.y versions; leaving rhocp URL"
        return 0
    fi
    log "plugin-catalog: pin rhocp repo to released ${new_ver}"
    bump_rhocp_version_in_file "${catalog_cf}" "${new_ver}"
}

# Empty --installroot (operator rpm-builder) needs --bare so glibc/coreutils
# land in the lockfile. Layered installs onto the base image stay on -f.
containerfile_uses_installroot() {
    local file="$1"
    [[ -f "${file}" ]] || return 1
    grep -qE -- '--installroot' "${file}"
}

# $1: file to inspect for --installroot
# $2: Containerfile path passed to -f (relative after cd into the repo)
# stdout: arguments after the rpm-lockfile-prototype binary.
rpm_lockfile_prototype_args() {
    local inspect="$1"
    local relative="$2"
    if containerfile_uses_installroot "${inspect}"; then
        printf '%s\n' "--bare rpms.in.yaml"
    else
        printf '%s\n' "-f ${relative} rpms.in.yaml"
    fi
}

update_rpm_lockfile() {
    local repo_dir="$1"
    local kind="$2"
    local rpm_tool="$3"
    local branch="$4"
    local containerfile rpm_err rpm_rc proto_args
    local -a proto_cmd=()
    containerfile=$(rpm_containerfile_for "${repo_dir}" "${kind}" "${branch}")

    # Guard (RHIDP-18915): a ":tag@" ref with an empty digest makes
    # rpm-lockfile-prototype die with a cryptic "Unknown format for image
    # specification" error. Refuse to regenerate the lockfile and say so.
    if grep -En '@([[:space:]]|$)' "${repo_dir}/${containerfile}" >/dev/null; then
        status_fail "${kind}" "${branch}" rpm_lock \
            "invalid image ref ending in '@' in ${containerfile}; fix the FROM line before regenerating rpms.lock.yaml"
        return 0
    fi

    [[ -f "${repo_dir}/${containerfile}" ]] || die "${repo_dir}: missing ${containerfile}"
    [[ -f "${repo_dir}/rpms.in.yaml" ]] || die "${repo_dir}: missing rpms.in.yaml"

    proto_args=$(rpm_lockfile_prototype_args "${repo_dir}/${containerfile}" "${containerfile}")

    log "RPM lockfile: $(basename "${repo_dir}") using ${containerfile} (${proto_args})"
    if [[ ${DRY_RUN} -eq 1 ]]; then
        echo "  dry-run: bump OpenShift N-el9-beta URLs in ${repo_dir}/rpms.in.yaml when present"
        echo "  dry-run: (cd ${repo_dir} && ${rpm_tool} ${proto_args})"
        echo "  dry-run: commit and push rpms.in.yaml and rpms.lock.yaml to open base-images PR branch (or chore/automated-update-repo-deps/${branch})"
        return 0
    fi

    bump_openshift_rpm_repos "${repo_dir}"

    pushd "${repo_dir}" >/dev/null
    rpm_err=$(mktemp)
    rpm_rc=0
    read -r -a proto_cmd <<< "${proto_args}"
    local attempt reason
    # Transient registry/skopeo failures (e.g. arm64 blob copy) are common
    # enough to retry once before recording a component failure (RHIDP-18915).
    for attempt in 1 2; do
        rpm_rc=0
        "${rpm_tool}" "${proto_cmd[@]}" 2>"${rpm_err}" || rpm_rc=$?
        [[ ${rpm_rc} -eq 0 ]] && break
        [[ ${attempt} -eq 1 ]] && warn "rpm-lockfile-prototype failed (attempt 1 of 2); retrying"
    done
    filter_rpm_lockfile_source_warnings <"${rpm_err}" >&2
    if [[ ${rpm_rc} -ne 0 ]]; then
        reason=$(rpm_lockfile_failure_reason <"${rpm_err}")
        status_fail "${kind}" "${branch}" rpm_lock "rpm-lockfile-prototype failed (${reason:-exit ${rpm_rc}}); keeping existing rpms.lock.yaml"
        git checkout -- rpms.lock.yaml rpms.in.yaml 2>/dev/null || true
        rm -f "${rpm_err}"
        popd >/dev/null
        return 0
    fi
    rm -f "${rpm_err}"
    commit_push_rpm_lockfile "${branch}"
    popd >/dev/null
}

find_open_base_images_pr_branch() {
    local base_branch="$1"
    if ! command -v gh >/dev/null 2>&1; then
        return 0
    fi
    gh pr list --base "${base_branch}" --state open --author "rhdh-bot" \
        --json headRefName \
        --jq '.[] | select(.headRefName | startswith("chore/automated-update-base-images")) | .headRefName' \
        2>/dev/null | head -n1
}

ensure_automation_branch() {
    local branch="$1"
    local current
    current=$(git rev-parse --abbrev-ref HEAD)

    if [[ "${current}" != "${branch}" ]]; then
        printf '%s\n' "${current}"
        return 0
    fi

    local pr_branch
    pr_branch=$(find_open_base_images_pr_branch "${branch}" || true)
    if [[ -n "${pr_branch}" ]]; then
        log "Switching to open base-images PR branch ${pr_branch}" >&2
        git checkout "${pr_branch}" >/dev/null
        printf '%s\n' "${pr_branch}"
        return 0
    fi

    # Funnel branch for every dependent-component bump this skill makes on a
    # repo when no base-images PR exists: rpm lockfile, node headers, catalog
    # builder, overlays versions.json, go.mod. Named for the content, not the
    # first kind that used it (RHIDP-18915).
    local dep_branch="chore/automated-update-repo-deps/${branch}"
    log "No automation PR branch; using ${dep_branch}" >&2
    git checkout -B "${dep_branch}" >/dev/null
    printf '%s\n' "${dep_branch}"
}

commit_push_paths() {
    local branch="$1"
    local message="$2"
    shift 2
    local paths=("$@")

    if [[ ${#paths[@]} -eq 0 ]]; then
        return 0
    fi

    local has_changes=0 path
    for path in "${paths[@]}"; do
        if ! git diff --quiet -- "${path}" 2>/dev/null \
            || ! git diff --cached --quiet -- "${path}" 2>/dev/null \
            || [[ -n "$(git ls-files --others --exclude-standard -- "${path}")" ]]; then
            has_changes=1
            break
        fi
    done
    if [[ ${has_changes} -eq 0 ]]; then
        return 0
    fi

    local current push_branch
    current=$(git rev-parse --abbrev-ref HEAD)
    push_branch="${current}"

    if [[ "${current}" == "${branch}" ]]; then
        # Capture only the branch name; git checkout/hooks must not leak into the refspec.
        push_branch=$(ensure_automation_branch "${branch}" | tail -n1)
    fi

    git add "${paths[@]}"
    if git diff --cached --quiet; then
        log "Nothing to commit for: ${paths[*]}"
        return 0
    fi

    git commit -s -m "${message}"
    if ! git push -u origin "${push_branch}"; then
        # A previous run can have pushed to this bot branch against an older main,
        # so the push is rejected as non-fast-forward. Rebasing is wrong here:
        # both sides edit the same generated lines (builder pins, release bumps,
        # PipelineRun params), a conflicted rebase leaves the checkout unusable
        # for the rest of the run, and a fresh MR would be opened against a
        # branch that still carries stale commits. This branch is bot-owned and
        # disposable, and this run just recomputed every change against current
        # ${branch}: replace the tip. The lease keeps this from touching anything
        # that is not the ref we just fetched.
        if [[ "${push_branch}" == chore/automated-* ]] \
            && git fetch -q origin "${push_branch}" \
            && git push --force-with-lease=refs/heads/"${push_branch}":"$(git rev-parse "refs/remotes/origin/${push_branch}")" \
                -u origin "${push_branch}"; then
            log "Pushed ${message} to origin/${push_branch} (replaced a previous run's commits)"
        else
            status_fail "${CURRENT_KIND:-unknown}" "${branch}" push "git push failed for origin/${push_branch}; commit remains local"
            return 0
        fi
    fi
    log "Pushed ${message} to origin/${push_branch}"

    if [[ "${push_branch}" == chore/automated-update-repo-deps/* ]] \
        && git remote get-url origin 2>/dev/null | grep -q 'github.com' \
        && command -v gh >/dev/null 2>&1 \
        && ! gh pr list --head "${push_branch}" --state open --json number -q '.[0].number' 2>/dev/null | grep -q .; then
        # Title from what the branch actually carries: the funnel branch is
        # shared by rpm-lockfile, node-headers, catalog and overlays updates,
        # and a fixed "update RPM lockfile" title mislabels node-only PRs
        # (RHIDP-18915).
        local subjects subject_count pr_title
        subjects=$(git log --format=%s "${branch}"..HEAD 2>/dev/null \
            | sed -e 's/ \[skip-build\]$//' | awk '!seen[$0]++')
        subject_count=$(grep -c . <<< "${subjects}" || true)
        if [[ "${subject_count}" -eq 1 ]]; then
            pr_title="${subjects} (${branch}) [skip-build]"
        else
            pr_title="chore: automated updates in branch (${branch}) [skip-build]"
        fi
        gh pr create \
            --base "${branch}" \
            --head "${push_branch}" \
            --title "${pr_title}" \
            --body "${CREATE_PR_BODY}" \
            2>/dev/null \
            || warn "Could not open repo-deps PR for ${push_branch}"
    fi
}

rhdh_nodejs_builder_image() {
    local containerfile="$1"
    grep -E '^FROM registry\.access\.redhat\.com/ubi[0-9]+/nodejs-[0-9]+:' "${containerfile}" \
        | grep -v minimal | head -1 | awk '{print $2}'
}

# Copy an image to a dir: layout with skopeo and untar the given --wildcards
# patterns from every layer in manifest order, so later layers overwrite
# earlier ones, matching how the container filesystem is assembled. Prints the
# extraction root on success (the caller owns cleanup); returns 1 when the
# copy or the manifest read fails, cleaning up after itself.
# CI runner pods cannot start any container (crun: mount proc: Permission
# denied, RHIDP-18915), so image contents — the node rpmdb, the go-toolset
# GOROOT — are read this way instead of running a container.
image_extract_paths() {
    local image="$1"
    shift
    local -a wildcards=("$@")
    local inspect_ref tmp dest digest
    command -v skopeo >/dev/null 2>&1 || return 1
    command -v jq >/dev/null 2>&1 || return 1
    command -v tar >/dev/null 2>&1 || return 1
    # skopeo rejects tag@digest refs; FROM lines carry digests
    inspect_ref=$(printf '%s' "${image}" | sed -E 's/:[^:@/]+(@sha256:[0-9a-f]+)$/\1/')
    tmp=$(mktemp -d)
    dest=$(mktemp -d)
    if ! skopeo copy --override-arch=amd64 "docker://${inspect_ref}" "dir:${tmp}" >/dev/null 2>&1; then
        rm -rf "${tmp}" "${dest}"
        return 1
    fi
    while IFS= read -r digest; do
        [[ -f "${tmp}/${digest}" ]] || continue
        tar -xf "${tmp}/${digest}" -C "${dest}" --wildcards "${wildcards[@]}" 2>/dev/null || true
    done < <(jq -r '.layers[].digest | split(":")[1]' "${tmp}/manifest.json" 2>/dev/null)
    rm -rf "${tmp}"
    printf '%s\n' "${dest}"
}

# Container-free node version: extract the image's rpmdb (see
# image_extract_paths) and query it with the local rpm. This is the primary
# source and the podman path below stays only as a fallback for
# runtime-capable hosts.
node_version_from_image_rpmdb() {
    local image="$1" dest dbdir version candidate
    command -v rpm >/dev/null 2>&1 || return 1
    dest=$(image_extract_paths "${image}" '*var/lib/rpm*' '*usr/lib/sysimage/rpm*') || return 1
    [[ -n "${dest}" ]] || return 1
    # ubi10 keeps the rpmdb under usr/lib/sysimage/rpm; ubi9 under var/lib/rpm
    dbdir=""
    for candidate in "${dest}/var/lib/rpm" "${dest}/usr/lib/sysimage/rpm"; do
        # compgen, not ls: ls fails when any single operand is missing
        if compgen -G "${candidate}/*.sqlite" >/dev/null 2>&1 \
            || compgen -G "${candidate}/Packages" >/dev/null 2>&1; then
            dbdir="${candidate}"
            break
        fi
    done
    if [[ -z "${dbdir}" ]]; then
        rm -rf "${dest}"
        return 1
    fi
    # ubi9 names the package "nodejs"; ubi10 names it "nodejs24"
    version=$(rpm -q --dbpath "${dbdir}" -a --qf '%{NAME} %{VERSION}\n' 2>/dev/null \
        | awk '$1 ~ /^nodejs[0-9]*$/ { print $2; exit }')
    rm -rf "${dest}"
    [[ -n "${version}" ]] || return 1
    printf 'v%s\n' "${version}"
}

node_version_from_image() {
    local image="$1" out err_file
    local runner=podman
    command -v podman >/dev/null 2>&1 || runner=docker
    out=$(node_version_from_image_rpmdb "${image}") || true
    if [[ -n "${out}" ]]; then
        printf '%s\n' "${out}"
        return 0
    fi
    err_file=$(mktemp) || return 1
    # Keep the runtime's stderr: an empty result must be diagnosable, not a
    # silent "could not read node version" (RHIDP-18915).
    # --network=host --cgroups=disabled: CI runner pods have a read-only
    # /proc/sys and cgroup fs. Creating any netns (even --network=none) makes
    # crun write /proc/sys/net/ipv4/ping_group_range and fail; host networking
    # skips netns creation, and the probe needs no isolation (RHIDP-18915).
    out=$("${runner}" run --rm --network=host --cgroups=disabled --entrypoint node "${image}" --version 2>"${err_file}") || true
    if [[ -z "$(tr -d '\n\r' <<< "${out}")" ]]; then
        warn "Node headers: ${runner} run failed for ${image##*/}: $(tr '\n' ' ' < "${err_file}" | cut -c1-2000)"
    fi
    rm -f "${err_file}"
    tr -d '\n\r' <<< "${out}"
}

container_runtime() {
    if command -v podman >/dev/null 2>&1; then
        echo podman
    elif command -v docker >/dev/null 2>&1; then
        echo docker
    fi
}

# builder.Containerfile runs `dnf install nodejs` before `node --version` for headers.
catalog_dnf_installs_nodejs_before_headers() {
    local catalog_cf="$1"
    awk '
        /^RUN NODE_HEADERS_VERSION=/ { exit }
        /dnf/ && /nodejs/ { found = 1 }
        END { exit found ? 0 : 1 }
    ' "${catalog_cf}"
}

nodejs_stream_major_from_image() {
    local image="$1"
    if [[ "${image}" =~ nodejs-([0-9]+) ]]; then
        echo "${BASH_REMATCH[1]}"
    fi
}

# Plain X.Y.Z of the newest nodejs RPM the image can install for that module stream.
nodejs_rpm_version_in_image() {
    local image="$1"
    local major="$2"
    local runner out
    runner=$(container_runtime)
    [[ -n "${runner}" && -n "${major}" ]] || return 0
    # --network=host --cgroups=disabled: read-only /proc/sys and cgroup fs on
    # runner pods make crun fail on netns creation and controller setup; dnf
    # needs network, and host networking avoids the netns entirely (RHIDP-18915).
    out=$("${runner}" run --rm --network=host --cgroups=disabled --user 0 --entrypoint bash "${image}" -lc \
        "dnf module enable nodejs:${major} -y >/dev/null && dnf repoquery -q --latest-limit 1 nodejs" \
        2>/dev/null) || return 0
    printf '%s\n' "${out}" | python3 -c '
import re
import sys

versions = set()
for line in sys.stdin:
    match = re.search(r"nodejs-(?:[0-9]+:)?([0-9]+\.[0-9]+\.[0-9]+)-", line)
    if match:
        versions.add(match.group(1))
if not versions:
    raise SystemExit(0)

def sort_key(version):
    return tuple(int(part) for part in version.split("."))

print(max(versions, key=sort_key))
'
}

# Newer of two Node versions (v-prefix optional). Empty input is ignored.
newer_node_plain() {
    local left="${1#v}"
    local right="${2#v}"
    if [[ -z "${left}" ]]; then
        printf '%s\n' "${right}"
        return 0
    fi
    if [[ -z "${right}" ]]; then
        printf '%s\n' "${left}"
        return 0
    fi
    printf '%s\n%s\n' "${left}" "${right}" | sort -V | tail -n1
}

# Headers version the catalog builder will see: image node, or a newer dnf nodejs RPM.
catalog_headers_plain_version() {
    local catalog_cf="$1"
    local image="$2"
    local image_version="" rpm_version="" major=""
    image_version=$(node_version_from_image "${image}") || true
    image_version="${image_version#v}"
    if catalog_dnf_installs_nodejs_before_headers "${catalog_cf}"; then
        major=$(nodejs_stream_major_from_image "${image}")
        rpm_version=$(nodejs_rpm_version_in_image "${image}" "${major}") || true
        if [[ -n "${rpm_version}" ]]; then
            log "plugin-catalog: dnf nodejs ${rpm_version} (image node ${image_version:-unknown})"
        else
            warn "plugin-catalog: could not repoquery nodejs in ${image}; using image node ${image_version:-unknown}"
        fi
    fi
    newer_node_plain "${image_version}" "${rpm_version}"
}

ensure_node_headers_files() {
    local node_plain="$1"
    local image="${2:-}"
    local headers_file=".nvm/releases/node-v${node_plain}-headers.tar.gz"
    local readme_file=".nvm/releases/README.adoc"
    local current_nvmrc=""
    mkdir -p .nvm/releases
    [[ -f .nvmrc ]] && current_nvmrc=$(tr -d '\n\r' < .nvmrc)
    if [[ ! -f "${headers_file}" ]]; then
        curl -fsSL "https://nodejs.org/dist/v${node_plain}/node-v${node_plain}-headers.tar.gz" \
            -o "${headers_file}"
    fi
    if [[ "${current_nvmrc}" != "${node_plain}" ]] \
        || ! nvm_readme_documents_version "${readme_file}" "v${node_plain}" \
        || ! nvm_readme_documents_image "${readme_file}" "${image}"; then
        echo "${node_plain}" > .nvmrc
        update_nvm_releases_readme "${readme_file}" "v${node_plain}" "${image}"
    fi
    remove_stale_header_tarballs "${headers_file}"
}

update_nvm_releases_readme() {
    local readme="$1"
    local node_version="$2"
    local image="${3:-}"

    [[ -f "${readme}" ]] || return 0

    # The version line carries no date: a dated line changes on every run and
    # opens MRs/PRs that only move the date (catalog !1070). "As of the last
    # commit" changes only when the version changes; the same sed migrates
    # the legacy dated form on the first fixed run.
    sed -i -E \
        -e "s@^As of (the last commit|[0-9]{4}/[0-9]{2}/[0-9]{2}), this version is \`v[^\`]*\`@As of the last commit, this version is \`${node_version}\`@" \
        -e "s|^The latest RPM is \`v[^\`]*\`\.|The latest RPM is \`${node_version}\`.|" \
        -e "s|^NODE_HEADERS_VERSION=v[0-9].*|NODE_HEADERS_VERSION=${node_version}|" \
        "${readme}"
    # Example `node --version` output in the first code block.
    sed -i -E "s/^v[0-9]+\\.[0-9]+\\.[0-9]+$/$(printf '%s' "${node_version}")/" "${readme}"
    # Example podman run image tags follow the pinned builder FROM tag
    # (digest stripped) so the README matches builder.Containerfile.
    if [[ -n "${image}" ]]; then
        sed -i -E "s|registry[.]access[.]redhat[.]com/ubi[0-9]+/nodejs-[0-9]+:[^ ]+|${image%%@*}|g" "${readme}"
    fi
}

nvm_readme_documents_version() {
    local readme="$1"
    local node_version="$2"
    [[ -f "${readme}" ]] || return 1
    # The dated legacy form is always stale: it would rewrite on every run
    # (catalog !1070), so only the dateless line counts as documenting the
    # version. This is also what migrates a dated README on the first run.
    grep -q "As of the last commit, this version is \`${node_version}\`" "${readme}" 2>/dev/null
}

nvm_readme_documents_image() {
    local readme="$1"
    local image="${2:-}"
    [[ -n "${image}" ]] || return 0
    [[ -f "${readme}" ]] || return 1
    grep -qF "${image%%@*}" "${readme}" 2>/dev/null
}

update_rhdh_node_headers() {
    local repo_dir="$1"
    local branch="$2"
    local containerfile
    containerfile=$(rhdh_nodejs_containerfile "${repo_dir}")

    [[ -n "${containerfile}" && -f "${containerfile}" ]] || return 0

    local image
    image=$(rhdh_nodejs_builder_image "${containerfile}")
    if [[ -z "${image}" ]]; then
        log "Node headers: no ubi*/nodejs builder image in Containerfile"
        return 0
    fi

    log "Node headers: checking node version from ${image##*/}"
    if [[ ${DRY_RUN} -eq 1 ]]; then
        echo "  dry-run: podman/docker run ${image} --version; refresh .nvm/releases, .nvmrc, README.adoc if changed"
        return 0
    fi

    if ! command -v podman >/dev/null 2>&1 && ! command -v docker >/dev/null 2>&1; then
        status_fail "rhdh" "${branch}" node_headers "Node headers: podman or docker required; skipping"
        return 0
    fi

    pushd "${repo_dir}" >/dev/null

    local node_version node_version_plain headers_file readme_file current_nvmrc old
    node_version=$(node_version_from_image "${image}") || true
    if [[ -z "${node_version}" ]]; then
        # Cannot determine is not stale: a CI container-runtime outage must not
        # autoclose otherwise-complete PRs. node_version_from_image already
        # warned with the runtime's stderr; downstream CI still checks headers
        # against the base image, so skipping here is safe (RHIDP-18915).
        warn "Node headers: cannot determine node version in ${image}; skipping check"
        popd >/dev/null
        return 0
    fi

    node_version_plain="${node_version#v}"
    headers_file=".nvm/releases/node-${node_version}-headers.tar.gz"
    readme_file=".nvm/releases/README.adoc"
    current_nvmrc=""
    [[ -f .nvmrc ]] && current_nvmrc=$(tr -d '\n\r' < .nvmrc)

    if [[ -f "${headers_file}" && "${current_nvmrc}" == "${node_version_plain}" ]] \
        && nvm_readme_documents_version "${readme_file}" "${node_version}" \
        && nvm_readme_documents_image "${readme_file}" "${image}"; then
        log "Node headers: already up to date (${node_version})"
        popd >/dev/null
        return 0
    fi

    log "Node headers: updating to ${node_version} (was ${current_nvmrc:-unset})"
    mkdir -p .nvm/releases
    curl -fsSL "https://nodejs.org/dist/${node_version}/node-${node_version}-headers.tar.gz" \
        -o "${headers_file}"
    echo "${node_version_plain}" > .nvmrc
    update_nvm_releases_readme "${readme_file}" "${node_version}" "${image}"

    for old in .nvm/releases/node-v*-headers.tar.gz; do
        [[ -e "${old}" && "${old}" != "${headers_file}" ]] || continue
        if git ls-files --error-unmatch "${old}" >/dev/null 2>&1; then
            git rm -f "${old}"
        else
            rm -f "${old}"
        fi
    done

    commit_push_paths "${branch}" "chore: update node headers to ${node_version} [skip-build]" \
        .nvmrc "${headers_file}" "${readme_file}"
    popd >/dev/null
}

pin_catalog_builder_from() {
    local catalog_cf="$1"
    local src_image="$2"
    python3 - "${catalog_cf}" "${src_image}" <<'PY'
import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
image = sys.argv[2]
text = path.read_text(encoding="utf-8")
pattern = re.compile(
    r"^FROM registry\.access\.redhat\.com/ubi[0-9]+/nodejs-[0-9]+:\S+",
    re.MULTILINE,
)
match = pattern.search(text)
if match is None:
    raise SystemExit("no ubi*/nodejs FROM line in catalog builder.Containerfile")
replacement = f"FROM {image}"
if match.group(0) == replacement:
    raise SystemExit(0)
path.write_text(pattern.sub(replacement, text, count=1), encoding="utf-8")
PY
}

rewrite_catalog_additional_tags() {
    local catalog_cf="$1"
    local node_plain="$2"
    sed -i -E "s/node-v[0-9]+\\.[0-9]+\\.[0-9]+/node-v${node_plain}/" "${catalog_cf}"
}

# Align the builder.Containerfile NODE_VERSION ENV with the headers version.
# The build fails early when the pin disagrees with the image's nodejs
# ("Base image includes nodejs X but we need Y"), so a catalog node update
# that bumps FROM, .nvmrc, and the headers tarball but leaves this ENV stale
# breaks every later MR that touches builder.Containerfile — including the
# weekly yarn bump's yarn_version pin (MR 1056, note 25705688).
rewrite_catalog_node_version_env() {
    local catalog_cf="$1"
    local node_plain="$2"
    sed -i -E "s/(^[[:space:]]*NODE_VERSION=\")v[0-9]+\\.[0-9]+\\.[0-9]+(\")/\\1v${node_plain}\\2/" "${catalog_cf}"
}

# Increment LABEL release="N" and the matching X.Y-N token in konflux.additional-tags.
# Leaves version=, rhdh.version=, and node-v* alone. Call once per catalog run.
bump_catalog_builder_release() {
    local catalog_cf="$1"
    [[ -f "${catalog_cf}" ]] || return 0
    python3 - "${catalog_cf}" <<'PY'
import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
version_match = re.search(r'(?m)^[ \t]+version="([0-9]+\.[0-9]+)"', text)
release_match = re.search(r'(?m)^[ \t]+release="([0-9]+)"', text)
if version_match is None or release_match is None:
    raise SystemExit(0)
version = version_match.group(1)
release = release_match.group(1)
new_release = str(int(release) + 1)
text, replaced = re.subn(
    r'release="' + re.escape(release) + r'"',
    'release="' + new_release + '"',
    text,
    count=1,
)
if replaced != 1:
    raise SystemExit(0)
tag = version + "-" + release
new_tag = version + "-" + new_release
lines = text.splitlines(keepends=True)
done = False
rewritten = []
for line in lines:
    if (not done) and ("konflux.additional-tags=" in line):
        if tag in line:
            line = line.replace(tag, new_tag, 1)
            done = True
    rewritten.append(line)
path.write_text("".join(rewritten), encoding="utf-8")
PY
}

# Point builder PipelineRun BASE_IMAGES at the Containerfile FROM image.
# Inserts the param when the task exists but the param does not.
sync_catalog_builder_pipeline_base_image() {
    local repo_dir="$1"
    local image="$2"
    local plr
    [[ -n "${image}" ]] || return 0
    shopt -s nullglob
    for plr in "${repo_dir}"/.tekton/plugin-catalog-builder*.yaml; do
        python3 - "${plr}" "${image}" <<'PY'
import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
image = sys.argv[2]
text = path.read_text(encoding="utf-8")
if "name: build-source-image" not in text:
    raise SystemExit(0)
quoted = '"' + image + '"'
pattern = re.compile(
    r"(name: BASE_IMAGES\n[ \t]+value: )(?:\"[^\"]*\"|[^\n]+)"
)
if pattern.search(text):
    updated = pattern.sub(lambda match: match.group(1) + quoted, text, count=1)
else:
    marker = text.find("name: build-source-image")
    rest = text[marker:]
    param = re.search(r"\n([ \t]+)- name:", rest)
    run_after = re.search(r"\n([ \t]*)runAfter:", rest)
    if param is None or run_after is None:
        raise SystemExit(0)
    indent = param.group(1)
    block = (
        indent
        + "- name: BASE_IMAGES\n"
        + indent
        + "  value: "
        + quoted
        + "\n"
    )
    at = marker + run_after.start() + 1
    updated = text[:at] + block + text[at:]
if updated != text:
    path.write_text(updated, encoding="utf-8")
PY
    done
    shopt -u nullglob
}

# Bump release once when builder.Containerfile is dirty, then align PipelineRuns.
finalize_catalog_builder_metadata() {
    local catalog_cf="$1"
    if git diff --quiet -- "${catalog_cf}" 2>/dev/null; then
        return 0
    fi
    if [[ "${CATALOG_RELEASE_BUMPED:-0}" -eq 0 ]]; then
        bump_catalog_builder_release "${catalog_cf}"
        CATALOG_RELEASE_BUMPED=1
    fi
    local image
    image=$(rhdh_nodejs_builder_image "${catalog_cf}")
    [[ -n "${image}" ]] || return 0
    sync_catalog_builder_pipeline_base_image "." "${image}"
}

commit_catalog_builder_paths() {
    local git_branch="$1"
    local message="$2"
    local catalog_cf="$3"
    shift 3
    finalize_catalog_builder_metadata "${catalog_cf}"
    local -a plrs=()
    local plr
    shopt -s nullglob
    for plr in .tekton/plugin-catalog-builder*.yaml; do
        plrs+=("${plr}")
    done
    shopt -u nullglob
    if [[ ${#plrs[@]} -gt 0 ]]; then
        commit_push_paths "${git_branch}" "${message}" "${catalog_cf}" "${plrs[@]}" "$@"
    else
        commit_push_paths "${git_branch}" "${message}" "${catalog_cf}" "$@"
    fi
}

copy_nvm_tree() {
    local src="$1"
    local dest="$2"
    local old
    mkdir -p "${dest}/.nvm/releases"
    /bin/cp -f "${src}/.nvmrc" "${dest}/.nvmrc"
    if [[ -f "${src}/.nvm/releases/README.adoc" ]]; then
        /bin/cp -f "${src}/.nvm/releases/README.adoc" "${dest}/.nvm/releases/README.adoc"
    fi
    for old in "${src}"/.nvm/releases/node-v*-headers.tar.gz; do
        [[ -e "${old}" ]] || continue
        /bin/cp -f "${old}" "${dest}/.nvm/releases/"
    done
}

remove_stale_header_tarballs() {
    local keep="$1"
    local old
    for old in .nvm/releases/node-v*-headers.tar.gz; do
        [[ -e "${old}" && "${old}" != "${keep}" ]] || continue
        if git ls-files --error-unmatch "${old}" >/dev/null 2>&1; then
            git rm -f "${old}"
        else
            rm -f "${old}"
        fi
    done
}

update_plugin_catalog_node() {
    local repo_dir="$1"
    local git_branch="$2"
    local rhdh_src="${3:-}"
    local catalog_cf="${repo_dir}/build/containerfiles/builder.Containerfile"
    [[ -f "${catalog_cf}" ]] || return 0

    local src_image="" node_plain="" rhdh_plain="" headers_file
    if [[ -n "${rhdh_src}" && -f "${rhdh_src}/.nvmrc" ]]; then
        src_image=$(rhdh_nodejs_builder_image "$(rhdh_nodejs_containerfile "${rhdh_src}")")
        rhdh_plain=$(tr -d '\n\r' < "${rhdh_src}/.nvmrc")
    fi

    if [[ ${DRY_RUN} -eq 1 ]]; then
        echo "  dry-run: pin ${catalog_cf} /rhocp/4.N/ to the latest released OpenShift 4.y"
        echo "  dry-run: pin ${catalog_cf} FROM to rhdh UBI node image"
        echo "  dry-run: headers from image node --version, or newer dnf repoquery nodejs when the builder dnf-installs nodejs"
        echo "  dry-run: skip copying an older rhdh .nvm/; rewrite konflux.additional-tags node-v*"
        echo "  dry-run: bump builder release and konflux.additional-tags X.Y-N when ${catalog_cf} changes"
        echo "  dry-run: set .tekton/plugin-catalog-builder*.yaml BASE_IMAGES to the builder FROM image"
        return 0
    fi

    pushd "${repo_dir}" >/dev/null
    CATALOG_RELEASE_BUMPED=0
    bump_catalog_builder_rhocp "${catalog_cf}"
    commit_catalog_builder_paths "${git_branch}" "chore: pin catalog builder rhocp to released OpenShift" \
        "${catalog_cf}"

    if ! command -v podman >/dev/null 2>&1 && ! command -v docker >/dev/null 2>&1; then
        status_fail "rhdh-plugin-catalog" "${git_branch}" catalog_node "plugin-catalog: podman or docker required to resolve node headers"
        popd >/dev/null
        return 0
    fi
    if [[ -n "${src_image}" ]]; then
        pin_catalog_builder_from "${catalog_cf}" "${src_image}"
    fi

    local catalog_image
    catalog_image=$(rhdh_nodejs_builder_image "${catalog_cf}")
    if [[ -z "${catalog_image}" ]]; then
        warn "plugin-catalog: no ubi*/nodejs FROM in ${catalog_cf}"
        # FROM / rhocp edits must be pushed before the next branch checkout.
        commit_catalog_builder_paths "${git_branch}" "chore: pin catalog builder" "${catalog_cf}"
        popd >/dev/null
        return 0
    fi

    node_plain=$(catalog_headers_plain_version "${catalog_cf}" "${catalog_image}")
    if [[ -z "${node_plain}" ]]; then
        status_fail "rhdh-plugin-catalog" "${git_branch}" catalog_node "plugin-catalog: could not resolve a Node headers version from ${catalog_image}"
        # Header resolution can fail after pin_catalog_builder_from already rewrote
        # builder.Containerfile. Commit that rewrite so weekly can open a GitLab MR
        # and the next branch checkout is not blocked by a dirty tree.
        commit_catalog_builder_paths "${git_branch}" "chore: pin catalog builder" "${catalog_cf}"
        popd >/dev/null
        return 0
    fi

    if [[ -n "${rhdh_src}" && -n "${rhdh_plain}" ]]; then
        if [[ "$(newer_node_plain "${rhdh_plain}" "${node_plain}")" == "${rhdh_plain}" ]]; then
            copy_nvm_tree "${rhdh_src}" "${repo_dir}"
            node_plain="${rhdh_plain}"
        else
            log "plugin-catalog: rhdh headers ${rhdh_plain} are older than builder nodejs ${node_plain}; not copying them"
            if [[ -f "${rhdh_src}/.nvm/releases/README.adoc" && ! -f .nvm/releases/README.adoc ]]; then
                mkdir -p .nvm/releases
                /bin/cp -f "${rhdh_src}/.nvm/releases/README.adoc" .nvm/releases/README.adoc
            fi
        fi
    fi

    ensure_node_headers_files "${node_plain}" "${catalog_image}"
    rewrite_catalog_additional_tags "${catalog_cf}" "${node_plain}"
    rewrite_catalog_node_version_env "${catalog_cf}" "${node_plain}"
    headers_file=".nvm/releases/node-v${node_plain}-headers.tar.gz"
    commit_catalog_builder_paths "${git_branch}" "chore: pin catalog builder to Node v${node_plain}" \
        "${catalog_cf}" .nvmrc "${headers_file}" .nvm/releases/README.adoc
    popd >/dev/null
}

update_overlays_node_version() {
    local repo_dir="$1"
    local git_branch="$2"
    local node_plain="${3:-}"
    local versions="${repo_dir}/versions.json"

    [[ -f "${versions}" ]] || return 0
    if [[ -z "${node_plain}" ]]; then
        status_fail "rhdh-plugin-export-overlays" "${git_branch}" overlays "overlays: no Node version from rhdh/.nvmrc; skipping versions.json"
        return 0
    fi

    if [[ ${DRY_RUN} -eq 1 ]]; then
        echo "  dry-run: set ${versions} node=${node_plain}"
        return 0
    fi

    pushd "${repo_dir}" >/dev/null
    python3 - "${versions}" "${node_plain}" <<'PY'
import json
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
wanted = sys.argv[2]
data = json.loads(path.read_text(encoding="utf-8"))
if data.get("node") == wanted:
    raise SystemExit(0)
data["node"] = wanted
path.write_text(json.dumps(data, indent=4) + "\n", encoding="utf-8")
PY
    commit_push_paths "${git_branch}" "chore: bump versions.json Node to ${node_plain}" versions.json
    popd >/dev/null
}

operator_go_toolset_image() {
    local dockerfile="$1"
    grep -E '^FROM registry\.access\.redhat\.com/ubi(9|10)/go-toolset:' "${dockerfile}" \
        | head -1 | awk '{print $2}'
}

# Scope is per repo, not per directive: the operator carries a go-toolset image
# on every branch (main and release-*), must-gather from release-2.* onward
# (release-1.* still builds with the Rust websocat stage and has no Go module).
# Which directive may move is decided by go_directive_bump_allowed.
go_mod_update_applies() {
    local kind="$1"
    local branch="$2"
    case "${kind}" in
        rhdh-operator) [[ "${branch}" == "main" || "${branch}" == release-* ]] ;;
        rhdh-must-gather) [[ "${branch}" == "main" || "${branch}" == release-2.* ]] ;;
        *) return 1 ;;
    esac
}

# The go directive is raised on main only. On a release branch it is that
# branch's declared compatibility surface, it is a hard floor for every
# consumer building the branch, and it selects the GODEBUG defaults compiled
# into the binary. Only a security fix that cannot land without it may raise it
# there, as Renovate's own PR — never as part of base-image maintenance.
go_directive_bump_allowed() {
    [[ "${1:-}" == "main" ]]
}

go_mod_containerfile_rel() {
    local repo_dir="$1"
    local kind="$2"
    local branch="$3"
    case "${kind}" in
        rhdh-operator) operator_dockerfile_rel "${repo_dir}" "${branch}" ;;
        rhdh-must-gather) printf '%s\n' "Containerfile" ;;
        *) return 1 ;;
    esac
}

# Print the godebug default token for a declared go version: 1.27.0 -> go1.27.
# Empty when the operand is not a go version, so callers can skip the edit.
go_mod_godebug_default() {
    local major minor _
    IFS=. read -r major minor _ <<< "${1#go}"
    if [[ -z "${major}" || -z "${minor}" ]]; then
        return 0
    fi
    echo "go${major}.${minor}"
}

# Print the current `godebug default=` token (for example go1.26), or nothing.
go_mod_godebug_pin() {
    sed -n -E 's/^godebug .*default=([^[:space:]]+).*/\1/p' go.mod 2>/dev/null | head -1
}

# $1 language version (1.26.0), $2 full toolchain (1.26.7), $3/$4/$5 are 0 or 1.
# Inserts a toolchain line when go.mod has none (must-gather) and a godebug pin
# when there is none (main). Never called to downgrade.
write_go_mod_versions() {
    local go_lang="$1"
    local go_full="$2"
    local bump_go="$3"
    local bump_toolchain="$4"
    local bump_godebug="${5:-0}"
    if [[ ${bump_go} -eq 1 ]]; then
        sed -i -e "s/^go .*/go ${go_lang}/" go.mod
    fi
    if [[ ${bump_toolchain} -eq 1 ]]; then
        if grep -qE '^toolchain ' go.mod; then
            sed -i -e "s/^toolchain .*/toolchain go${go_full}/" go.mod
        else
            sed -i -e "/^go /a toolchain go${go_full}" go.mod
        fi
    fi
    if [[ ${bump_godebug} -eq 1 ]]; then
        local pin
        pin=$(go_mod_godebug_default "${go_lang}")
        if [[ -n "${pin}" ]]; then
            if grep -qE '^godebug .*default=[^[:space:]]+' go.mod; then
                sed -i -E "s/^(godebug .*)default=[^[:space:]]+/\1default=${pin}/" go.mod
            elif grep -qE '^toolchain ' go.mod; then
                sed -i -e "/^toolchain /a godebug default=${pin}" go.mod
            else
                sed -i -e "/^go /a godebug default=${pin}" go.mod
            fi
        fi
    fi
}

go_version_from_toolset_image() {
    local image="$1" env_version
    # Prefer image config Env: go-toolset images carry VERSION=<go X.Y.Z>,
    # readable with skopeo — no container runtime needed, so this works on CI
    # runner pods where podman cannot start containers (RHIDP-18915).
    # skopeo rejects tag@digest refs ("both a tag and digest are currently
    # not supported"), and FROM lines carry digests; normalize to the
    # digest-only ref (RHIDP-18915).
    local inspect_ref
    inspect_ref=$(printf '%s' "${image}" | sed -E 's/:[^:@/]+(@sha256:[0-9a-f]+)$/\1/')
    env_version=$(skopeo inspect --no-tags "docker://${inspect_ref}" 2>/dev/null \
        | jq -r '.Env[]? | select(startswith("VERSION="))' 2>/dev/null \
        | sed -r -e "s/VERSION=//")
    if [[ "${env_version}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        printf '%s\n' "${env_version}"
        return 0
    fi
    # Fallback: run the toolchain binary where a container runtime works.
    local runner=podman
    command -v podman >/dev/null 2>&1 || runner=docker
    "${runner}" run --rm --network=host --cgroups=disabled --entrypoint go "${image}" version 2>/dev/null \
        | awk '{print $3}' | sed 's/^go//'
}

go_mod_language_version() {
    local full="$1"
    local major minor
    IFS=. read -r major minor _ <<< "${full}"
    echo "${major}.${minor}.0"
}

# Return 0 if version $1 is greater than or equal to version $2.
# Accepts optional "go" prefix. Empty operands are not greater-or-equal.
go_version_gte() {
    local left="${1#go}" right="${2#go}"
    [[ -n "${left}" && -n "${right}" ]] || return 1
    [[ "$(printf '%s\n%s\n' "${left}" "${right}" | sort -V | tail -n1)" == "${left}" ]]
}

# Normalize a Go version or pin ("1.26.4", "go1.26", "1.26") to "X.Y".
# Empty output when the operand is not a go version.
go_version_minor_line() {
    local v="${1#go}" major minor _
    [[ -n "${v}" ]] || return 0
    IFS=. read -r major minor _ <<< "${v}"
    [[ -n "${major}" && -n "${minor}" ]] || return 0
    echo "${major}.${minor}"
}

# Return 0 when both versions share a major.minor line (go1.26.11, 1.26.0).
# Accepts optional "go" prefix and Renovate pins ("1.26"). Empty operands
# never share a line.
go_version_same_minor() {
    local left right
    left=$(go_version_minor_line "${1}")
    right=$(go_version_minor_line "${2}")
    [[ -n "${left}" && -n "${right}" && "${left}" == "${right}" ]]
}

# True when $1 sits on a Go minor ABOVE line $2 (for example 1.27.4 over 1.26).
go_version_above_line() {
    local v="${1#go}" pin="${2#go}"
    [[ -n "${v}" && -n "${pin}" ]] || return 1
    go_version_gte "${v}" "${pin}.0" && ! go_version_same_minor "${v}" "${pin}"
}


# The repo's declared Go line from Renovate constraints.go ("1.26"), or empty
# when .github/renovate.json has no pin. Run inside the repo directory.
go_mod_renovate_go_line() {
    jq -r '.constraints.go // empty' .github/renovate.json 2>/dev/null
}

# Set the Renovate constraints.go pin to "X.Y" in .github/renovate.json.
# Run inside the repo directory; main only (go-version-policy.md TL;DR:
# Renovate reads the pin from the default branch only).
write_renovate_go_pin() {
    local tmp
    tmp=$(mktemp)
    jq --arg go "$1" '.constraints.go = $go' .github/renovate.json > "${tmp}" \
        && mv "${tmp}" .github/renovate.json
}

# Extract the go-toolset image's GOROOT without a container runtime (see
# image_extract_paths): untar usr/lib/golang and hand the tree to go mod tidy,
# which runs it natively because CI runner pods cannot start any container
# (crun: mount `proc` to `proc`: Permission denied, RHIDP-18915). Prints the
# extracted root directory on success; the caller owns cleanup.
go_toolchain_root_from_image() {
    local image="$1" dest
    # RHEL go-toolset installs the toolchain under /usr/lib/golang
    dest=$(image_extract_paths "${image}" '*usr/lib/golang*') || return 1
    [[ -n "${dest}" ]] || return 1
    if [[ ! -x "${dest}/usr/lib/golang/bin/go" ]]; then
        rm -rf "${dest}"
        return 1
    fi
    printf '%s\n' "${dest}"
}

# Run `go mod tidy` with the toolset image's Go, so go.mod and go.sum agree
# after a directive edit. Prefers the container-free path above (CI runner
# pods cannot start containers, RHIDP-18915); falls back to running tidy in
# the toolset container on hosts that can. Returns non-zero when neither
# path works; the caller then restores go.mod / go.sum instead of committing
# an untidied module.
go_mod_tidy() {
    # go mod tidy with cold caches downloads the whole module graph, so one
    # transient proxy error (proxy.golang.org stream errors on large zips)
    # must not cost the component its bump: retry, and keep the output for
    # the job log when every attempt fails (RHIDP-18915).
    local image="$1"
    local repo_dir="$2"
    local attempt tidy_log
    for attempt in 1 2 3; do
        tidy_log=$(mktemp)
        if go_mod_tidy_once "${image}" "${repo_dir}" > "${tidy_log}" 2>&1; then
            rm -f "${tidy_log}"
            return 0
        fi
        if [[ ${attempt} -lt 3 ]]; then
            log "Go toolchain: go mod tidy failed (attempt ${attempt}); retrying after 10s"
            sed -e 's/^/    /' "${tidy_log}" | tail -n 3
            rm -f "${tidy_log}"
            sleep 10
        else
            log "Go toolchain: go mod tidy failed after ${attempt} attempts; last output:"
            sed -e 's/^/    /' "${tidy_log}" | head -n 20
            rm -f "${tidy_log}"
            return 1
        fi
    done
}

go_mod_tidy_once() {
    local image="$1"
    local repo_dir="$2"
    local extract_root
    extract_root=$(go_toolchain_root_from_image "${image}") || extract_root=""
    if [[ -n "${extract_root}" ]]; then
        local goroot="${extract_root}/usr/lib/golang"
        # GOTOOLCHAIN=local: never download another toolchain; go.mod already
        # pins this image's version. Caches stay under /tmp, and the invoking
        # uid keeps the checkout's ownership (no userns mapping needed).
        if ( cd "${repo_dir}" && \
             GOROOT="${goroot}" GOTOOLCHAIN=local HOME=/tmp \
             GOCACHE=/tmp/go-cache GOPATH=/tmp/go-pkg \
             "${goroot}/bin/go" mod tidy ); then
            rm -rf "${extract_root}"
            return 0
        fi
        rm -rf "${extract_root}"
    fi
    local runner=podman
    command -v podman >/dev/null 2>&1 || runner=docker
    command -v "${runner}" >/dev/null 2>&1 || return 1
    local -a user_args
    if [[ "${runner}" == "podman" ]]; then
        # Rootless podman rejects --user for an id it cannot map (setgroups);
        # keep-id keeps the checkout owned by the invoking user instead.
        user_args=(--userns=keep-id)
    else
        user_args=(--user "$(id -u):$(id -g)")
    fi
    # --cgroups=disabled: the same read-only cgroup fs that breaks the
    # probes (RHIDP-18915) breaks tidy's crun sandbox; tidy needs no cgroups.
    # --network=host avoids netns creation the same way (RHIDP-18915).
    "${runner}" run --rm --network=host --cgroups=disabled "${user_args[@]}" \
        -e HOME=/tmp -e GOCACHE=/tmp/go-cache -e GOPATH=/tmp/go \
        -v "${repo_dir}:/src:Z" -w /src \
        --entrypoint go "${image}" mod tidy
}

update_operator_go_mod() {
    local repo_dir="$1"
    local branch="$2"
    local kind="${3:-rhdh-operator}"
    local dockerfile

    if ! go_mod_update_applies "${kind}" "${branch}"; then
        log "Go toolchain: skipping go.mod update on ${branch} (no Go module on this branch)"
        return 0
    fi

    dockerfile=$(go_mod_containerfile_rel "${repo_dir}" "${kind}" "${branch}")
    dockerfile="${repo_dir}/${dockerfile}"

    [[ -f "${repo_dir}/go.mod" && -f "${dockerfile}" ]] || return 0

    local image
    image=$(operator_go_toolset_image "${dockerfile}")
    [[ -n "${image}" ]] || return 0

    log "Go toolchain: checking version from ${image##*/}"
    if [[ ${DRY_RUN} -eq 1 ]]; then
        echo "  dry-run: align go.mod toolchain (and the go directive on main) with go version from ${image}"
        return 0
    fi

    if ! command -v podman >/dev/null 2>&1 && ! command -v docker >/dev/null 2>&1 \
        && ! command -v skopeo >/dev/null 2>&1; then
        status_fail "${kind}" "${branch}" go "Go toolchain: podman, docker or skopeo required; skipping go.mod update"
        return 0
    fi

    pushd "${repo_dir}" >/dev/null

    local go_full go_lang current_toolchain
    go_full=$(go_version_from_toolset_image "${image}") || true
    if [[ -z "${go_full}" ]]; then
        status_fail "${kind}" "${branch}" go "Go toolchain: could not read go version from ${image}"
        popd >/dev/null
        return 0
    fi

    go_lang=$(go_mod_language_version "${go_full}")
    current_toolchain=$(grep -E '^toolchain ' go.mod 2>/dev/null | awk '{print $2}' || true)
    local current_go current_plain bump_go=0 bump_toolchain=0 bump_godebug=0
    current_go=$(grep -E '^go ' go.mod 2>/dev/null | awk '{print $2}' || true)
    current_plain="${current_toolchain#go}"

    # Never lower go.mod to match an older toolset image. A newer toolchain
    # (for example from Renovate) is valid in Konflux local-toolchain mode.
    # The go directive moves on main only; on a release branch the gap to the
    # image is expected and only the toolchain directive follows the image.

    # The Go line rules follow rhdh-operator docs/go-version-policy.md (see
    # its TL;DR). On main the go directive tracks the go-toolset image and the
    # Renovate pin (.github/renovate.json constraints.go, for example "1.26")
    # must match it — a minor bump on main updates both in the same commit.
    # On a release-* branch the go directive is frozen and the toolchain never
    # crosses the Go line: the cap is the newer of the Renovate pin and the
    # current go directive (RHIDP-18915). Hermeto resolves gomod dependencies
    # against the branch's go line and rejects a newer-minor toolchain
    # ("Required/recommended Go toolchain version 'x' is not supported yet"),
    # and Renovate itself pins golang-version to patch updates within
    # constraints.go. The cap also implements the exception path: when a
    # security fix raises a release branch's go line (and the pin with it),
    # later runs keep aligning the toolchain to patch releases of that new,
    # larger line — otherwise the .y value never moves on a release branch.
    local cap_line renovate_line
    cap_line=$(go_version_minor_line "${current_go}")
    renovate_line=$(go_version_minor_line "$(go_mod_renovate_go_line)")
    if [[ -n "${renovate_line}" ]] && { [[ -z "${cap_line}" ]] || \
        [[ "$(printf '%s\n%s\n' "${cap_line}" "${renovate_line}" | sort -V | tail -n1)" == "${renovate_line}" ]]; }; then
        cap_line="${renovate_line}"
    fi

    # Repair drift above the Go line (RHIDP-18915): the Renovate pin is the
    # source of truth for the go 1.y version on every branch, main included,
    # so a go/toolchain/godebug sitting above it comes back down to the pin.
    # (must-gather #674 and operator #4292 raised the pin to match drifted
    # go.mod lines instead — the opposite of the policy.) Lowering to the pin
    # is repair; lowering to match an older image stays forbidden.
    if [[ -n "${renovate_line}" ]] \
        && { go_version_above_line "${current_go}" "${renovate_line}" \
             || go_version_above_line "${current_plain}" "${renovate_line}" \
             || go_version_above_line "$(go_mod_godebug_pin)" "${renovate_line}"; }; then
        local repair_go=0 repair_toolchain=0 repair_godebug=0 target_go="${current_go}" target_tc="${current_plain}"
        if go_version_above_line "${current_go}" "${renovate_line}"; then
            repair_go=1
            target_go="${renovate_line}.0"
        fi
        if go_version_above_line "${current_plain}" "${renovate_line}"; then
            repair_toolchain=1
            # The toolchain lands on the image's Go when the image carries the
            # pin's line, else on the pin's .0; Renovate raises the patch from
            # there within the line.
            if go_version_same_minor "${go_full}" "${renovate_line}"; then
                target_tc="${go_full}"
            else
                target_tc="${renovate_line}.0"
            fi
        fi
        if go_version_above_line "$(go_mod_godebug_pin)" "${renovate_line}" \
            || { [[ ${repair_go} -eq 1 ]] && [[ -z "$(go_mod_godebug_pin)" ]]; }; then
            repair_godebug=1
        fi
        log "Go toolchain: repairing go.mod back to the Go line ${renovate_line} on ${branch} (go ${current_go} / ${current_toolchain:-none} / godebug $(go_mod_godebug_pin || echo none) sit above the pin; RHIDP-18915)"
        write_go_mod_versions "${target_go}" "${target_tc}" "${repair_go}" "${repair_toolchain}" "${repair_godebug}"
        if ! go_mod_tidy "${image}" "${repo_dir}"; then
            log "Go toolchain: go mod tidy failed; restoring go.mod / go.sum"
            git checkout -- go.mod go.sum .github/renovate.json 2>/dev/null || true
            status_fail "${kind}" "${branch}" go "Go toolchain: go mod tidy failed after repairing go.mod"
            popd >/dev/null
            return 0
        fi
        local post_repair_go
        post_repair_go=$(grep -E '^go ' go.mod 2>/dev/null | awk '{print $2}' || true)
        if [[ -n "${target_go}" && "${post_repair_go}" != "${target_go}" ]]; then
            log "Go toolchain: go mod tidy moved the go directive to ${post_repair_go}; restoring go.mod / go.sum"
            git checkout -- go.mod go.sum .github/renovate.json 2>/dev/null || true
            status_fail "${kind}" "${branch}" go "Go toolchain: go mod tidy changed the go directive from ${target_go} to ${post_repair_go} during repair"
            popd >/dev/null
            return 0
        fi
        commit_push_paths "${branch}" "chore: repair go.mod to the Renovate go line ${renovate_line} [skip-build]" go.mod go.sum
        popd >/dev/null
        return 0
    fi

    if go_directive_bump_allowed "${branch}"; then
        if [[ -z "${current_go}" ]] || ! go_version_gte "${current_go}" "${go_lang}"; then
            bump_go=1
        fi
        # The pin is the ceiling on main too: an image whose Go crosses the
        # pin's line does not move the directive. Raise constraints.go
        # deliberately to take a new minor.
        if [[ ${bump_go} -eq 1 && -n "${renovate_line}" ]] \
            && go_version_above_line "${go_lang}" "${renovate_line}"; then
            bump_go=0
            log "Go toolchain: not raising go to ${go_lang} on ${branch} (image crosses the Renovate pin ${renovate_line})"
        fi
    elif [[ -n "${current_go}" ]] && ! go_version_gte "${current_go}" "${go_lang}"; then
        log "Go toolchain: keeping go ${current_go} on ${branch} (go directive is main-only; toolchain only)"
    fi

    local expected_go="${current_go}"
    if [[ ${bump_go} -eq 1 ]]; then
        expected_go="${go_lang}"
    fi

    # On main the toolchain follows the (possibly just-bumped) go directive;
    # on a release branch it stays within the cap — the newer of the Renovate
    # pin and the frozen go directive. Patch releases within the line are how
    # the branch keeps standard-library security fixes; when the image's Go
    # is a newer minor than the allowed line, keep the toolchain pin and let
    # the Dockerfile FROM bump ship alone.
    local toolchain_line="${expected_go}"
    if ! go_directive_bump_allowed "${branch}"; then
        toolchain_line="${cap_line}"
    fi
    if [[ -z "${current_plain}" ]] || ! go_version_gte "${current_plain}" "${go_full}"; then
        if go_version_same_minor "${toolchain_line}" "${go_full}"; then
            bump_toolchain=1
        else
            log "Go toolchain: not bumping toolchain on ${branch} (image go${go_full} crosses the Go line ${toolchain_line}; the .y value never moves on a release branch; RHIDP-18915)"
        fi
    fi

    # On main the Renovate pin must equal the go directive's minor, so a minor
    # bump includes .github/renovate.json constraints.go in the same commit.
    # This also repairs a pin left behind by an earlier bump (go 1.27.0 + pin
    # "1.26"). Release branches never edit the pin: Renovate reads it from
    # the default branch only (go-version-policy.md TL;DR).
    local bump_pin=0
    if go_directive_bump_allowed "${branch}" && [[ -f .github/renovate.json ]]; then
        local wanted_line
        wanted_line=$(go_version_minor_line "${expected_go}")
        if [[ -n "${wanted_line}" && "${renovate_line}" != "${wanted_line}" ]]; then
            bump_pin=1
        fi
    fi

    # On main the pin must equal the go directive, so it moves with it. This also
    # repairs a pin left behind by an earlier bump (go 1.27.0 + go1.26 pin).
    if go_directive_bump_allowed "${branch}"; then
        local resulting_go="${current_go}" wanted_pin
        if [[ ${bump_go} -eq 1 ]]; then
            resulting_go="${go_lang}"
        fi
        wanted_pin=$(go_mod_godebug_default "${resulting_go}")
        if [[ -n "${wanted_pin}" && "$(go_mod_godebug_pin)" != "${wanted_pin}" ]]; then
            bump_godebug=1
        fi
    fi

    if [[ ${bump_go} -eq 0 && ${bump_toolchain} -eq 0 && ${bump_godebug} -eq 0 && ${bump_pin} -eq 0 ]]; then
        if [[ "${current_plain}" == "${go_full}" ]]; then
            log "Go toolchain: already aligned with go${go_full}"
        else
            log "Go toolchain: keeping ${current_toolchain} (newer than image go${go_full}; will not downgrade)"
        fi
        popd >/dev/null
        return 0
    fi

    local changes=""
    if [[ ${bump_go} -eq 1 ]]; then
        changes="${changes} go ${go_lang}"
    fi
    if [[ ${bump_toolchain} -eq 1 ]]; then
        changes="${changes} toolchain go${go_full}"
    fi
    if [[ ${bump_godebug} -eq 1 ]]; then
        changes="${changes} godebug default=$(go_mod_godebug_default "${expected_go}")"
    fi
    if [[ ${bump_pin} -eq 1 ]]; then
        changes="${changes} renovate constraints.go $(go_version_minor_line "${expected_go}")"
    fi
    log "Go toolchain: updating go.mod (${changes# }) (forward only)"
    write_go_mod_versions "${go_lang}" "${go_full}" "${bump_go}" "${bump_toolchain}" "${bump_godebug}"
    if [[ ${bump_pin} -eq 1 ]]; then
        write_renovate_go_pin "$(go_version_minor_line "${expected_go}")"
    fi

    # go.mod and go.sum must agree after a directive edit, so tidy before the
    # commit and refuse to push a module that could not be tidied.
    if ! go_mod_tidy "${image}" "${repo_dir}"; then
        log "Go toolchain: go mod tidy failed; restoring go.mod / go.sum"
        git checkout -- go.mod go.sum .github/renovate.json 2>/dev/null || true
        status_fail "${kind}" "${branch}" go "Go toolchain: go mod tidy failed after editing go.mod"
        popd >/dev/null
        return 0
    fi

    # tidy also rewrites the go directive when a module in the graph declares a
    # higher language version. That is a deliberate decision, never a side
    # effect: restore and report instead of silently moving the floor.
    local post_go
    post_go=$(grep -E '^go ' go.mod 2>/dev/null | awk '{print $2}' || true)
    if [[ -n "${expected_go}" && "${post_go}" != "${expected_go}" ]]; then
        log "Go toolchain: go mod tidy moved the go directive to ${post_go}; restoring go.mod / go.sum"
        git checkout -- go.mod go.sum .github/renovate.json 2>/dev/null || true
        status_fail "${kind}" "${branch}" go "Go toolchain: go mod tidy changed the go directive from ${expected_go} to ${post_go}"
        popd >/dev/null
        return 0
    fi

    local -a mod_paths=(go.mod go.sum)
    if [[ ${bump_pin} -eq 1 ]]; then
        mod_paths+=(.github/renovate.json)
    fi
    commit_push_paths "${branch}" "chore: align go.mod with ${image%%:*} go${go_full} [skip-build]" "${mod_paths[@]}"
    popd >/dev/null
}

run_analyze() {
    local scripts_branch="$1"
    local update_script scripts_dir analyze_script repo_dir

    ensure_tools skopeo
    update_script=$(resolve_update_base_images_script "${scripts_branch}")
    scripts_dir=$(dirname "${update_script}")
    fetch_gitlab_script "${scripts_branch}" "getLatestImageTags.sh" "${scripts_dir}"

    analyze_script="${SCRIPT_DIR}/analyze-base-images.sh"
    [[ -x "${analyze_script}" ]] || chmod +x "${analyze_script}"

    local -a analyze_args=(-s "${scripts_dir}")
    for repo_dir in "${REPO_DIRS[@]}"; do
        analyze_args+=(-w "$(cd "${repo_dir}" && pwd)")
    done

    "${analyze_script}" "${analyze_args[@]}"
}

commit_push_rpm_lockfile() {
    local branch="$1"

    if git diff --quiet rpms.lock.yaml rpms.in.yaml 2>/dev/null \
        && git diff --cached --quiet rpms.lock.yaml rpms.in.yaml 2>/dev/null; then
        log "RPM lockfile: no changes in rpms.lock.yaml or rpms.in.yaml"
        return 0
    fi

    local current
    current=$(git rev-parse --abbrev-ref HEAD)
    if [[ "${current}" == "${branch}" ]]; then
        local pr_branch
        pr_branch=$(find_open_base_images_pr_branch "${branch}" || true)
        if [[ -n "${pr_branch}" ]]; then
            log "RPM lockfile: attaching to open base-images PR branch ${pr_branch}"
            git stash push -m "rpm-lock" -- rpms.lock.yaml rpms.in.yaml
            git checkout "${pr_branch}"
            git stash pop || true
        else
            ensure_automation_branch "${branch}" >/dev/null
        fi
    fi

    commit_push_paths "${branch}" "chore: update rpms.lock.yaml [skip-build]" rpms.lock.yaml rpms.in.yaml
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        -b|--branch) BRANCH="$2"; shift 2 ;;
        --update-base-images-script) UPDATE_BASE_IMAGES_SCRIPT="$2"; shift 2 ;;
        --rpm-lockfile-prototype) RPM_LOCKFILE_PROTOTYPE="$2"; shift 2 ;;
        --status-file) STATUS_FILE="$2"; shift 2 ;;
        --parent-dir)
            discover_repos_in_parent "$2"
            shift 2
            ;;
        --skip-base) SKIP_BASE=1; shift ;;
        --skip-rpm) SKIP_RPM=1; shift ;;
        --dirty) ALLOW_DIRTY=1; shift ;;
        --push)
            BASE_IMAGE_ARGS=(--pr)
            shift
            ;;
        --no-pr)
            BASE_IMAGE_ARGS=(--no-push)
            shift
            ;;
        --dry-run) DRY_RUN=1; shift ;;
        --analyze) ANALYZE=1; shift ;;
        --catalog-branch-for) CATALOG_BRANCH_FOR="$2"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        --) shift; break ;;
        -*) die "Unknown option: $1 (try --help)" ;;
        *)
            [[ -e "$1/.git" ]] || die "Not a git repo: $1"
            REPO_DIRS+=("$1")
            shift
            ;;
    esac
done

while [[ $# -gt 0 ]]; do
    is_git_checkout "$1" || die "Not a git repo: $1"
    REPO_DIRS+=("$1")
    shift
done

# Pure mapper for callers (e.g. weekly-maintenance) — no repo checkouts required.
if [[ -n "${CATALOG_BRANCH_FOR}" ]]; then
    catalog_git_branch_for "${CATALOG_BRANCH_FOR}"
    exit 0
fi

if [[ ${ANALYZE} -eq 0 ]]; then
    [[ -n "${BRANCH}" ]] || { usage; exit 1; }
    validate_branch "${BRANCH}"
elif [[ -z "${BRANCH}" ]]; then
    BRANCH="main"
else
    validate_branch "${BRANCH}"
fi

if [[ ${#REPO_DIRS[@]} -eq 0 ]]; then
    if is_git_checkout "." && [[ "$(detect_repo_kind "$(pwd)")" != "unknown" ]]; then
        REPO_DIRS=("$(pwd)")
    else
        die "No repo directories found. Pass REPO_DIR paths or --parent-dir."
    fi
fi

SCRIPTS_BRANCH=$(scripts_branch_for "${BRANCH}")

if [[ ${ANALYZE} -eq 1 ]]; then
    run_analyze "${SCRIPTS_BRANCH}"
    exit 0
fi

# Export default agentic PR body for createPR.sh / gh pr create unless the caller
# already set CREATE_PR_BODY (weekly leaves it unset and comments provenance).
ensure_create_pr_body "${BRANCH}"

if [[ ${SKIP_BASE} -eq 0 ]]; then
    ensure_tools jq skopeo curl
    command -v gh >/dev/null 2>&1 || warn "gh not found; --pr will fail if updateBaseImages.sh needs to open a PR"
fi

UPDATE_SCRIPT=""
RPM_TOOL=""
if [[ ${SKIP_BASE} -eq 0 ]]; then
    UPDATE_SCRIPT=$(resolve_update_base_images_script "${SCRIPTS_BRANCH}")
fi
if [[ ${SKIP_RPM} -eq 0 ]]; then
    RPM_TOOL=$(resolve_rpm_lockfile_prototype)
fi
command -v gh >/dev/null 2>&1 || warn "gh not found; automation commits may not reach an open PR"

order_repo_dirs() {
    local -a ordered=()
    local want d
    for want in rhdh rhdh-operator rhdh-must-gather rhdh-plugin-catalog rhdh-plugin-export-overlays; do
        for d in "${REPO_DIRS[@]}"; do
            if [[ "$(detect_repo_kind "${d}")" == "${want}" ]]; then
                ordered+=("${d}")
            fi
        done
    done
    REPO_DIRS=("${ordered[@]}")
}

order_repo_dirs

RHDH_NODE_REPO=""
RHDH_NODE_PLAIN=""

declare -A SEEN_KIND=()
for repo_dir in "${REPO_DIRS[@]}"; do
    repo_dir=$(cd "${repo_dir}" && pwd)
    kind=$(detect_repo_kind "${repo_dir}")
    CURRENT_KIND="${kind}"
    [[ "${kind}" != "unknown" ]] || die "${repo_dir}: cannot detect repo type (rhdh, rhdh-operator, rhdh-must-gather, rhdh-plugin-catalog, or rhdh-plugin-export-overlays)"
    if [[ -n "${SEEN_KIND[${kind}]:-}" ]]; then
        warn "Skipping duplicate ${kind} repo: ${repo_dir}"
        continue
    fi
    SEEN_KIND[${kind}]=1

    local_git_branch="${BRANCH}"
    if [[ "${kind}" == "rhdh-plugin-catalog" ]]; then
        local_git_branch=$(catalog_git_branch_for "${BRANCH}")
    fi

    echo "=================================================="
    log "Processing ${kind} (${repo_dir}) @ ${local_git_branch}"
    if [[ ${DRY_RUN} -eq 1 ]]; then
        log "dry-run: would checkout ${local_git_branch} in ${repo_dir}"
    elif [[ "${SKIP_CHECKOUT:-0}" -eq 1 ]]; then
        log "Skipping checkout; staying on $(git -C "${repo_dir}" rev-parse --abbrev-ref HEAD)"
    else
        checkout_branch "${repo_dir}" "${local_git_branch}"
    fi

    if [[ ${SKIP_BASE} -eq 0 \
        && "${kind}" != "rhdh-plugin-export-overlays" \
        && "${kind}" != "rhdh-plugin-catalog" ]]; then
        update_base_images "${repo_dir}" "${local_git_branch}" "${SCRIPTS_BRANCH}" "${UPDATE_SCRIPT}"
    fi
    if [[ ${SKIP_RPM} -eq 0 \
        && "${kind}" != "rhdh-plugin-catalog" \
        && "${kind}" != "rhdh-plugin-export-overlays" ]]; then
        update_rpm_lockfile "${repo_dir}" "${kind}" "${RPM_TOOL}" "${local_git_branch}"
    fi
    if [[ "${kind}" == "rhdh" ]]; then
        update_rhdh_node_headers "${repo_dir}" "${local_git_branch}"
        RHDH_NODE_REPO="${repo_dir}"
        [[ -f "${repo_dir}/.nvmrc" ]] && RHDH_NODE_PLAIN=$(tr -d '\n\r' < "${repo_dir}/.nvmrc")
    fi
    if [[ "${kind}" == "rhdh-operator" || "${kind}" == "rhdh-must-gather" ]]; then
        update_operator_go_mod "${repo_dir}" "${local_git_branch}" "${kind}"
    fi
    if [[ "${kind}" == "rhdh-plugin-catalog" ]]; then
        update_plugin_catalog_node "${repo_dir}" "${local_git_branch}" "${RHDH_NODE_REPO}"
        [[ -f "${repo_dir}/.nvmrc" ]] && RHDH_NODE_PLAIN=$(tr -d '\n\r' < "${repo_dir}/.nvmrc")
    fi
    if [[ "${kind}" == "rhdh-plugin-export-overlays" ]]; then
        update_overlays_node_version "${repo_dir}" "${local_git_branch}" "${RHDH_NODE_PLAIN}"
    fi
done

log "Done. Review open PRs for base image, RPM lockfile, node header, catalog builder, overlays, and go.mod updates."

# RHIDP-18915: a failed RPM lock / node header / go resolution used to leave the
# base-image bump in place, so the caller opened an incomplete PR. Exit non-zero
# so callers stop trusting the branch, and keep the reason in --status-file.
if [[ ${FAILURES} -gt 0 ]]; then
    echo "[ERROR] ${FAILURES} component update(s) failed; see warnings above (RHIDP-18915)" >&2
    exit 1
fi
