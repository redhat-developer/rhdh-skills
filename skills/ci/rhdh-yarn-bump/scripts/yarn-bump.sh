#!/usr/bin/env bash
# Multi-repo Yarn Berry 4.x bump. Mutator: bump-yarn.js.
# Opens PRs/MRs via sibling skills/ci/rhdh-pr-mr with attribution and an
# optional Jira key (omit for Jira-less scheduled runs).
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
BUMP_JS="${SCRIPT_DIR}/bump-yarn.js"
: "${CREATE_PR_MR:=${SCRIPT_DIR}/../../rhdh-pr-mr/scripts/create-pr-mr.sh}"
TOPIC="chore/automated-yarn-bump"
BOT_NAME="rhdh-bot service account"
BOT_EMAIL="rhdh-bot@redhat.com"

BRANCH="main"
TO=""
DRY_RUN=0
PUSH=1
WORKDIR=""
RC=0
GH_BIN_ROOT=""
YARN_BIN=""
# Per-repo failure ledger, one line each: slug, repo URL, open MR/PR
# URL (empty when unknown), error, action. Defaults inside WORKDIR; the
# weekly-maintenance job overrides it with RHDH_YARN_FAILURES_FILE so its
# end-of-log summary can name the repo, link it, and state the fix instead
# of a bare exit code (RHIDP-18799).
FAILURES_FILE=""
# HTTP status (or "000") of the last GitLab MR check that failed, set by
# has_open_gl_mr for the process_gl caller that records the failure.
GL_API_STATUS=""
ISSUE="${JIRA_ISSUE:-}"
# Attribution of whatever produced the bump. A scheduled script names itself and
# claims no model; an agent run overrides it with --attribution or
# RHDH_ATTRIBUTION and fills in the parts it knows.
ATTRIBUTION="${RHDH_ATTRIBUTION:-${RHDH_ASSISTED_BY:-rhdh-yarn-bump}}"

GH_REPOS=(
  redhat-developer/rhdh-plugins
  redhat-developer/rhdh
  redhat-developer/rhdh-plugin-export-overlays
  redhat-developer/rhdh-cli
)
GL_REPOS=(
  rhidp/rhdh
  rhidp/rhdh-plugin-catalog
)

usage() {
  cat <<'EOF'
Usage:
  yarn-bump.sh [--to VER] [--branch main] [--issue KEY] [--attribution ATTR]
               [--dry-run] [--no-push] [--workdir DIR]

Resolves latest Yarn 4.x when --to is omitted. Clones GitHub then GitLab CEE,
runs bump-yarn.js --from-all. Downloads the Yarn CLI once and passes --bin so
each PR/MR commits yarn-<to>.cjs. If that download fails, GitLab falls back to
copying the binary from a GitHub bump. Commits as rhdh-bot and opens PRs/MRs on
chore/automated-yarn-bump via rhdh-pr-mr, with the attribution trailer and,
when --issue is given, the Jira link that opener adds.

ATTR follows the opener's grammar: '<tool> (<agent> + <model> (<provider>), thinking: <level>)'.
Only the parts that are known are written. Default: rhdh-yarn-bump.

Env: GITHUB_TOKEN or GH_TOKEN; PRIVATE_TOKEN (GitLab CEE git); PRIVATE_API_TOKEN
     (GitLab CEE REST, optional: rhidp group PAT; falls back to PRIVATE_TOKEN);
     CREATE_PR_MR (optional);
     JIRA_ISSUE (optional: standing ticket; omit for Jira-less runs);
     RHDH_ATTRIBUTION or RHDH_ASSISTED_BY (optional override);
     RHDH_YARN_FAILURES_FILE (optional: per-repo failure ledger, pipe-separated).
EOF
}

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -h | --help) usage; exit 0 ;;
      --to) TO="${2:?}"; shift 2 ;;
      --branch) BRANCH="${2:?}"; shift 2 ;;
      --issue) ISSUE="${2:?}"; shift 2 ;;
      --attribution | --assisted-by) ATTRIBUTION="${2:?}"; shift 2 ;;
      --workdir) WORKDIR="${2:?}"; shift 2 ;;
      --dry-run) DRY_RUN=1; shift ;;
      --no-push) PUSH=0; shift ;;
      *) echo "Unknown: $1" >&2; exit 1 ;;
    esac
  done
}

preflight() {
  local bin
  for bin in node npm jq git curl; do
    command -v "$bin" >/dev/null || { echo "[ERROR] need ${bin}" >&2; exit 1; }
  done
  [[ -f "${BUMP_JS}" ]] || { echo "[ERROR] missing ${BUMP_JS}" >&2; exit 1; }
  [[ -f "${CREATE_PR_MR}" ]] || { echo "[ERROR] missing ${CREATE_PR_MR} (rhdh-pr-mr skill)" >&2; exit 1; }
  if [[ -n "${ISSUE}" && ! "${ISSUE}" =~ ^[A-Z][A-Z0-9]+-[0-9]+$ ]]; then
    echo "[ERROR] --issue KEY must look like RHIDP-12345" >&2
    exit 1
  fi
  if [[ "${ATTRIBUTION}" == *$'\n'* ]] || [[ ! "${ATTRIBUTION}" =~ [^[:space:]] ]]; then
    echo "[ERROR] attribution must be a single non-blank line" >&2
    exit 1
  fi
  if [[ -z "${TO}" ]]; then
    TO=$(npm view @yarnpkg/cli versions --json \
      | jq -r '[.[] | select(test("^4\\.[0-9]+\\.[0-9]+$"))] | last')
    [[ -n "${TO}" && "${TO}" != "null" ]] || { echo "[ERROR] no Yarn 4.x on npm" >&2; exit 1; }
  fi
  echo "[INFO] yarn bump to=${TO} branch=${BRANCH}"
}

fetch_yarn_bin() {
  local dest="${WORKDIR}/yarn-${TO}.cjs"
  local url="https://repo.yarnpkg.com/${TO}/packages/yarnpkg-cli/bin/yarn.js"
  if [[ ! "${TO}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "[ERROR] refusing to fetch Yarn version ${TO}" >&2
    exit 1
  fi
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[INFO] dry-run: would curl -fsSL ${url}"
    return 0
  fi
  if curl -fsSL --retry 3 -o "${dest}" "${url}" \
    && [[ "$(head -c 19 "${dest}")" == "#!/usr/bin/env node" ]]; then
    chmod +x "${dest}"
    YARN_BIN="${dest}"
    echo "[INFO] fetched ${url}"
    return 0
  fi
  rm -f "${dest}"
  echo "[WARN] Yarn CLI download failed; GitHub still runs yarn set version, GitLab copies a GitHub binary when one exists" >&2
  YARN_BIN=""
}


bump_args() {
  local dest="$1"
  local -n _args="$2"
  _args=(--to "${TO}" --from-all --root "${dest}")
  if [[ -n "${YARN_BIN}" && -f "${YARN_BIN}" ]]; then
    _args+=(--bin "${YARN_BIN}")
  fi
}

github_clone_url() {
  local slug="$1"
  local tok="${GITHUB_TOKEN:-${GH_TOKEN:-}}"
  if [[ -n "${tok}" ]]; then
    printf 'https://x-access-token:%s@github.com/%s.git' "${tok}" "${slug}"
  else
    printf 'https://github.com/%s.git' "${slug}"
  fi
}

record_failure() {
  # record_failure <slug> <repo_url> <mr_url> <error> <action>
  [[ -n "${FAILURES_FILE:-}" ]] || return 0
  printf '%s|%s|%s|%s|%s\n' "$1" "$2" "$3" "$4" "$5" >>"${FAILURES_FILE}"
}

clone_repo() {
  local url="$1" dest="$2"
  git clone --branch "${BRANCH}" --single-branch --depth 50 "${url}" "${dest}"
  git -C "${dest}" config user.name "${BOT_NAME}"
  git -C "${dest}" config user.email "${BOT_EMAIL}"
}

has_open_gh_pr() {
  local dir="$1"
  command -v gh >/dev/null || return 1
  gh pr list --repo "$(git -C "${dir}" remote get-url origin | sed -E 's#.*github.com[:/]##; s#\.git$##')" \
    --base "${BRANCH}" --state open --author rhdh-bot \
    --json headRefName,url 2>/dev/null \
    | jq -e --arg p "${TOPIC}" '[.[] | select(.headRefName | startswith($p))] | length > 0' >/dev/null
}

has_open_gl_mr() {
  # 0 = open MR found, 1 = none found (or no token: unchecked), 2 = the GitLab
  # API itself failed. 2 must not be treated as "no MR": a 403 from a
  # scope-less token once made every repo look MR-less, so the bump proceeded
  # and its push fought a live MR's branch (RHIDP-18799).
  # One request carries both the body and the HTTP status: a second probe
  # round trip would double the latency for no information. git cannot answer
  # this (a branch outlives its MR — that is the stale-tip case the explicit
  # lease handles), and an SSH ls-remote handshake costs more than the API
  # call (~5s vs ~0.6s measured); glab wraps this same endpoint and is not in
  # the preflight (node npm jq git curl), so curl it is.
  local slug="$1"
  # API token first (rhidp group PAT); the git PAT is the fallback for local
  # single-token runs. Neither scope alone can do both jobs (RHIDP-18799).
  local tok="${PRIVATE_API_TOKEN:-${PRIVATE_TOKEN:-}}"
  local host="${CI_SERVER_HOST:-gitlab.cee.redhat.com}"
  [[ -n "${tok}" ]] || return 1
  local enc http body found
  enc=$(printf '%s' "${slug}" | jq -sRr @uri)
  body=$(mktemp)
  http=$(curl -sS -o "${body}" -w '%{http_code}' --header "PRIVATE-TOKEN: ${tok}" \
    "https://${host}/api/v4/projects/${enc}/merge_requests?state=opened&target_branch=${BRANCH}") || http="000"
  if [[ "${http}" != "200" ]]; then
    echo "[ERROR] GitLab API answered ${http} for ${slug}; cannot check for open ${TOPIC}* MR" >&2
    GL_API_STATUS="${http}"
    rm -f "${body}"
    return 2
  fi
  found=0
  jq -e --arg p "${TOPIC}" '[.[] | select(.source_branch | startswith($p))] | length > 0' "${body}" >/dev/null || found=$?
  rm -f "${body}"
  # jq -e: 0 = MR found, 1 = none; anything else is a parse failure, treat as
  # unknown (2) rather than "no MR".
  [[ "${found}" -le 1 ]] || found=2
  return "${found}"
}

# Yarn rewrites .yarnrc.yml with double quotes; repos that run prettier:check
# (rhdh-cli) reject that. Format changed files before the commit when the
# repo defines a prettier script. Missing node_modules is a hard failure so
# we do not open a PR CI will reject.
apply_repo_formatters() {
  [[ -f package.json ]] || return 0
  jq -e '.scripts["prettier:check"] or .scripts["prettier:fix"]' package.json >/dev/null 2>&1 || return 0
  local changed=()
  local f
  while IFS= read -r f; do
    [[ -n "${f}" ]] && changed+=("${f}")
  done < <(git diff --name-only --diff-filter=ACMR)
  [[ ${#changed[@]} -gt 0 ]] || return 0
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[INFO] dry-run: would prettier --write ${#changed[@]} changed files"
    return 0
  fi
  # A fresh clone has neither node_modules nor a PnP setup, and yarn run
  # needs one of them ("Couldn't find the node_modules state file"). Install
  # before the first prettier attempt so it succeeds outright; the first
  # yarn invocation also warms corepack's download of the pinned version.
  if [[ ! -d node_modules && ! -f .pnp.cjs ]]; then
    echo "[INFO] fresh clone: yarn install before prettier" >&2
    if ! yarn install --immutable; then
      echo "[ERROR] yarn install failed; refusing to commit an unformatted tree that CI prettier:check would reject" >&2
      return 1
    fi
  fi
  echo "[INFO] prettier --write (${#changed[@]} files)"
  if ! yarn prettier --ignore-unknown --write -- "${changed[@]}"; then
    # Unexpected (install state exists): retry once in case it went stale.
    echo "[WARN] prettier failed; reinstalling dependencies and retrying" >&2
    if ! yarn install --immutable; then
      echo "[ERROR] yarn install failed; refusing to commit an unformatted tree that CI prettier:check would reject" >&2
      return 1
    fi
    if ! yarn prettier --ignore-unknown --write -- "${changed[@]}"; then
      echo "[ERROR] prettier failed after install; refusing to commit an unformatted tree that CI prettier:check would reject" >&2
      return 1
    fi
  fi
}

# A catalog builder.Containerfile whose NODE_VERSION pin disagrees with the
# .nvm/ headers fails its build early ("Base image includes nodejs X but we
# need Y") — the state a partial base-images update leaves behind (MR 1056,
# note 25705688). The yarn bump rewrites yarn_version in that file, which
# rebuilds the builder, so it repairs the pin to the headers version in the
# same MR; with no headers tarball at all it drops the Containerfile edit so
# this MR does not rebuild a broken builder.
repair_catalog_builder_node() {
  local dir="$1" slug="$2" repo_url="$3"
  pushd "${dir}" >/dev/null
  local cf="build/containerfiles/builder.Containerfile"
  if [[ ! -f "${cf}" ]] || git diff --quiet -- "${cf}"; then
    popd >/dev/null
    return 0
  fi
  local pin headers
  pin=$(sed -nE 's/^[[:space:]]*NODE_VERSION="v([0-9][0-9.]*)".*/\1/p' "${cf}" | head -n1)
  headers=$(basename "$(ls .nvm/releases/node-v*-headers.tar.gz 2>/dev/null | head -n1)" 2>/dev/null)
  headers="${headers#node-v}"
  headers="${headers%-headers.tar.gz}"
  if [[ -z "${headers}" ]]; then
    echo "[WARN] ${slug}: no node headers in .nvm/releases; keeping builder.Containerfile yarn pin unchanged" >&2
    git checkout -- "${cf}"
    record_failure "${slug}" "${repo_url}" "" \
      "builder.Containerfile yarn pin not bumped: no node headers tarball in .nvm/releases" \
      "a partial base-images update left the catalog builder without node headers; run /rhdh-base-images for rhdh-plugin-catalog, then rerun the yarn bump"
    popd >/dev/null
    return 0
  fi
  if [[ -n "${pin}" && "${pin}" != "${headers}" ]]; then
    echo "[INFO] ${slug}: aligning builder NODE_VERSION v${pin} with node headers v${headers} (partial base-images update)" >&2
    sed -i.bak -E "s/(^[[:space:]]*NODE_VERSION=\")v[0-9][0-9.]*(\")/\\1v${headers}\\2/" "${cf}"
    rm -f "${cf}.bak"
  fi
  popd >/dev/null
}

commit_and_pr() {
  local dir="$1" slug="$2" repo_url="$3"
  local title="chore(deps): bump Yarn to ${TO}"
  local body body_file
  pushd "${dir}" >/dev/null
  if [[ -z "$(git status --porcelain)" ]]; then
    echo "[INFO] ${slug}: no diff"
    popd >/dev/null
    return 0
  fi
  if ! apply_repo_formatters; then
    echo "[ERROR] ${slug}: formatter failed; skipping commit/PR" >&2
    record_failure "${slug}" "${repo_url}" "" \
      "formatter failed; no commit or PR was made" \
      "yarn install or prettier failed for this repo; the error is above in the log"
    popd >/dev/null
    RC=1
    return 0
  fi
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[INFO] dry-run: would commit/PR ${slug}"
    popd >/dev/null
    return 0
  fi
  git add -A
  local trailer="Assisted-By: ${ATTRIBUTION}"
  if [[ "${ATTRIBUTION}" =~ ^(Generated-by|Assisted-By):[[:space:]] ]]; then
    trailer="${ATTRIBUTION}"
  fi
  git commit -s \
    -m "$(printf 'chore(deps): bump Yarn to %s\n\nOpened by yarn-bump.sh (rhdh-yarn-bump skill).\n' "${TO}")" \
    -m "${trailer}"
  if [[ "${PUSH}" -eq 0 ]]; then
    echo "[INFO] ${slug}: committed, --no-push"
    popd >/dev/null
    return 0
  fi
  body_file=$(mktemp)
  body="$(printf '## Summary\n- Bump Yarn Berry to `%s`.\n\n## Test plan\n- [ ] `yarn --version` is %s\n' "${TO}" "${TO}")"
  printf '%s\n' "${body}" >"${body_file}"
  local opener_args=(--cwd "${dir}" --base "${BRANCH}" --head "${TOPIC}"
    --title "${title}" --body-file "${body_file}"
    --attribution "${ATTRIBUTION}" --label ok-to-test --no-open)
  if [[ -n "${ISSUE}" ]]; then
    opener_args+=(--issue "${ISSUE}")
  fi
  if ! GITLAB_PIPELINE="${GITLAB_PIPELINE:-true}" \
    "${CREATE_PR_MR}" "${opener_args[@]}"; then
    # A failed opener must fail the run: swallowing it here once left a
    # rejected push reported as "yarn-bump done (rc=0)" (RHIDP-18799).
    echo "[ERROR] create-pr-mr failed for ${slug}" >&2
    record_failure "${slug}" "${repo_url}" "" \
      "create-pr-mr failed; the commit exists locally but the PR/MR may be missing" \
      "inspect the opener output above in the log; the ${TOPIC} branch may be pushed without an open PR/MR"
    RC=1
  fi
  rm -f "${body_file}"
  popd >/dev/null
}

process_gh() {
  local slug="$1"
  local name dest
  name=$(basename "${slug}")
  dest="${WORKDIR}/${name}"
  echo "=== ${slug} ==="
  if ! clone_repo "$(github_clone_url "${slug}")" "${dest}"; then
    echo "[ERROR] clone failed ${slug}"
    record_failure "${slug}" "https://github.com/${slug}" "" "clone failed" \
      "check GITHUB_TOKEN and network; the clone error is above in the log"
    RC=1; return
  fi
  if has_open_gh_pr "${dest}"; then
    echo "[INFO] skip ${slug}: open ${TOPIC}* PR"; return
  fi
  local args=()
  bump_args "${dest}" args
  if ! node "${BUMP_JS}" "${args[@]}"; then
    echo "[ERROR] bump failed ${slug}"
    record_failure "${slug}" "https://github.com/${slug}" "" "bump-yarn.js failed" \
      "the lock-refresh error is above in the log; rerun yarn-bump.sh or bump this repo manually"
    RC=1; return
  fi
  if [[ -z "${GH_BIN_ROOT}" && -f "${dest}/.yarn/releases/yarn-${TO}.cjs" ]]; then
    GH_BIN_ROOT="${dest}"
  fi
  commit_and_pr "${dest}" "${slug}" "https://github.com/${slug}" || RC=1
}

process_gl() {
  local slug="$1"
  local name dest url host tok user
  name=$(basename "${slug}")
  dest="${WORKDIR}/gl-${name}"
  host="${CI_SERVER_HOST:-gitlab.cee.redhat.com}"
  tok="${PRIVATE_TOKEN:-}"
  user="${CI_PROJECT_NAME:-oauth2}"
  if [[ -n "${tok}" ]]; then
    url="https://${user}:${tok}@${host}/${slug}.git"
  else
    url="https://${host}/${slug}.git"
  fi
  echo "=== gitlab ${slug} ==="
  if ! clone_repo "${url}" "${dest}"; then
    echo "[ERROR] clone failed ${slug}"
    record_failure "${slug}" "https://${host}/${slug}" "" "clone failed" \
      "check PRIVATE_TOKEN and network; the clone error is above in the log"
    RC=1; return
  fi
  local gl_rc=0
  has_open_gl_mr "${slug}" || gl_rc=$?
  if [[ "${gl_rc}" -eq 0 ]]; then
    echo "[INFO] skip ${slug}: open ${TOPIC}* MR"; return
  elif [[ "${gl_rc}" -eq 2 ]]; then
    echo "[ERROR] ${slug}: cannot check for open MRs; skipping repo so we do not push a duplicate branch" >&2
    record_failure "${slug}" "https://${host}/${slug}" "" \
      "cannot check for open MRs (GitLab API answered ${GL_API_STATUS:-error}); repo skipped so we do not push a duplicate branch" \
      "the job's PRIVATE_TOKEN cannot list merge requests on this repo; fix its scopes in the weekly-maintenance CI variables, then rerun the job"
    RC=1
    return
  fi
  local args=()
  bump_args "${dest}" args
  if [[ -z "${YARN_BIN}" ]]; then
    if [[ -n "${GH_BIN_ROOT}" ]]; then
      args+=(--copy-bin "${GH_BIN_ROOT}")
    else
      echo "[WARN] no fetched yarn-${TO}.cjs and no GitHub copy; GL bump may fail without binary"
    fi
  fi
  if ! node "${BUMP_JS}" "${args[@]}"; then
    echo "[ERROR] bump failed ${slug}"
    record_failure "${slug}" "https://${host}/${slug}" "" "bump-yarn.js failed" \
      "the lock-refresh error is above in the log; rerun yarn-bump.sh or bump this repo manually"
    RC=1; return
  fi
  if [[ "${slug}" == "rhidp/rhdh-plugin-catalog" ]]; then
    repair_catalog_builder_node "${dest}" "${slug}" "https://${host}/${slug}"
  fi
  commit_and_pr "${dest}" "${slug}" "https://${host}/${slug}" || RC=1
}

main() {
  parse_args "$@"
  preflight
  if [[ -z "${WORKDIR}" ]]; then
    WORKDIR=$(mktemp -d)
    trap 'rm -rf "${WORKDIR}"' EXIT
  fi
  mkdir -p "${WORKDIR}"
  FAILURES_FILE="${RHDH_YARN_FAILURES_FILE:-${WORKDIR}/yarn-bump-failures.txt}"
  : >"${FAILURES_FILE}"
  fetch_yarn_bin
  for slug in "${GH_REPOS[@]}"; do process_gh "${slug}"; done
  for slug in "${GL_REPOS[@]}"; do process_gl "${slug}"; done
  if [[ -s "${FAILURES_FILE}" ]]; then
    echo "[INFO] per-repo failures recorded in ${FAILURES_FILE}"
  fi
  echo "[INFO] yarn-bump done (rc=${RC})"
  exit "${RC}"
}

# Sourced by tests to reach commit_and_pr without cloning or downloading.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
