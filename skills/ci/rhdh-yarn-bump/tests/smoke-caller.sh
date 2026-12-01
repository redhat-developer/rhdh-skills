#!/usr/bin/env bash
# Smoke tests for yarn-bump.sh's caller half: the attribution trailer it commits
# and the metadata it forwards to create-pr-mr.sh. No clone, npm, or curl.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
SH="${ROOT}/scripts/yarn-bump.sh"

bash -n "${SH}"
command -v shellcheck >/dev/null && shellcheck --severity=warning "${SH}"

work=$(mktemp -d)
trap 'rm -rf "${work}"' EXIT

# Stands in for create-pr-mr.sh and records exactly what it was called with.
recorder="${work}/create-pr-mr"
cat >"${recorder}" <<'REC'
#!/usr/bin/env bash
printf '%s\n' "$@" >>"${RECORDER_LOG:?}"
REC
chmod +x "${recorder}"

attribution="rhdh-yarn-bump (pi + DeepSeek V4.1 Flash, thinking: off)"

# run_case <label> <RHDH_ATTRIBUTION|""> <expected trailer line> <expected forwarded value> <JIRA_ISSUE|"">
run_case() {
  local label="$1" attr="$2" expected="$3" forwarded="$4" issue="${5:-RHIDP-1234}"
  local repo="${work}/repo-${label}" log="${work}/log-${label}"
  : >"${log}"
  git init -q "${repo}"
  git -C "${repo}" config user.email 'bot@example.com'
  git -C "${repo}" config user.name 'bot'
  git -C "${repo}" config commit.gpgsign false
  printf 'x\n' >"${repo}/file.txt"
  (
    # Attribution and issue are read when the script is sourced, so set the env
    # first; the remaining globals are reset by that source, so set them after.
    export RECORDER_LOG="${log}" CREATE_PR_MR="${recorder}"
    if [[ -n "${issue}" ]]; then
      export JIRA_ISSUE="${issue}"
    else
      unset JIRA_ISSUE
    fi
    if [[ -n "${attr}" ]]; then
      export RHDH_ATTRIBUTION="${attr}"
    else
      unset RHDH_ATTRIBUTION RHDH_ASSISTED_BY
    fi
    # shellcheck source=/dev/null
    source "${SH}"
    export TO=4.18.1 BRANCH=main TOPIC=chore/automated-yarn-bump DRY_RUN=0 PUSH=1
    commit_and_pr "${repo}" 'example/repo' 'https://github.com/example/repo'
  )
  git -C "${repo}" log -1 --format=%B | git interpret-trailers --parse \
    | grep -Fxq "${expected}" || {
    echo "${label}: commit trailer is not '${expected}'" >&2
    exit 1
  }
  if [[ -n "${issue}" ]]; then
    grep -Fxq -- '--issue' "${log}" && grep -Fxq -- "${issue}" "${log}" || {
      echo "${label}: --issue ${issue} not forwarded" >&2
      exit 1
    }
  else
    if grep -Fxq -- '--issue' "${log}"; then
      echo "${label}: --issue must not be forwarded without a key" >&2
      exit 1
    fi
  fi
  grep -Fxq -- '--attribution' "${log}" && grep -Fxq -- "${forwarded}" "${log}" || {
    echo "${label}: --attribution '${forwarded}' not forwarded" >&2
    exit 1
  }
}

run_case 'full' "${attribution}" "Assisted-By: ${attribution}" "${attribution}"
# No env: the scheduled bump names the script and claims no model.
run_case 'default' '' 'Assisted-By: rhdh-yarn-bump' 'rhdh-yarn-bump'
# A value that already carries a trailer key is kept verbatim, never re-prefixed.
run_case 'verbatim' 'Generated-by: ci-runner' 'Generated-by: ci-runner' 'Generated-by: ci-runner'
# Jira-less scheduled run: no key, so the opener is invoked without --issue.
run_case 'no-issue' '' 'Assisted-By: rhdh-yarn-bump' 'rhdh-yarn-bump' ''

# Preflight rejects metadata the opener would reject anyway, before any clone.
if TO=4.18.1 JIRA_ISSUE=RHIDP-1234 "${SH}" --workdir "${work}/wd" --attribution '   ' >/dev/null 2>&1; then
  echo 'expected blank attribution to fail' >&2
  exit 1
fi
if TO=4.18.1 JIRA_ISSUE=garbage "${SH}" --workdir "${work}/wd" >/dev/null 2>&1; then
  echo 'expected malformed Jira issue to fail' >&2
  exit 1
fi
# A missing Jira issue is valid now: preflight must pass for Jira-less runs.
# Sourcing resolves SCRIPT_DIR to this tests dir, so BUMP_JS is re-pointed at
# the real script before preflight runs (used by the sourced script, not here).
# shellcheck disable=SC1090,SC2034
if ! (unset JIRA_ISSUE RHDH_ATTRIBUTION RHDH_ASSISTED_BY; source "${SH}"; TO=4.18.1; BUMP_JS="${ROOT}/scripts/bump-yarn.js"; preflight) >/dev/null 2>&1; then
  echo 'expected missing Jira issue to pass preflight' >&2
  exit 1
fi

# The failure ledger: one line per failed repo, pipe-separated: slug, repo URL, MR URL,
# error, action) so the weekly-maintenance summary can name the repo, link it,
# and state the fix instead of a bare exit code (RHIDP-18799).
fail_recorder="${work}/create-pr-mr-fail"
cat >"${fail_recorder}" <<'REC'
#!/usr/bin/env bash
echo 'simulated opener failure' >&2
exit 1
REC
chmod +x "${fail_recorder}"

repo="${work}/repo-opener-fail"
ledger="${work}/ledger.tsv"
: >"${ledger}"
git init -q "${repo}"
git -C "${repo}" config user.email 'bot@example.com'
git -C "${repo}" config user.name 'bot'
git -C "${repo}" config commit.gpgsign false
printf 'x\n' >"${repo}/file.txt"
(
  export CREATE_PR_MR="${fail_recorder}"
  unset JIRA_ISSUE RHDH_ATTRIBUTION RHDH_ASSISTED_BY
  # shellcheck source=/dev/null
  source "${SH}"
  export TO=4.18.1 BRANCH=main TOPIC=chore/automated-yarn-bump DRY_RUN=0 PUSH=1
  # shellcheck disable=SC2034 # read by record_failure in the sourced script
  FAILURES_FILE="${ledger}"
  commit_and_pr "${repo}" 'example/repo' 'https://github.com/example/repo'
  [[ "${RC}" -eq 1 ]] || { echo 'opener failure must set RC=1' >&2; exit 1; }
)
line=$(cat "${ledger}")
[[ "${line}" == 'example/repo|https://github.com/example/repo||create-pr-mr failed; the commit exists locally but the PR/MR may be missing|'* ]] || {
  echo "opener failure not recorded in ledger: ${line}" >&2
  exit 1
}

# record_failure is a no-op without a ledger (tests source the script without
# running main, so FAILURES_FILE stays empty).
(
  # shellcheck source=/dev/null
  source "${SH}"
  unset FAILURES_FILE
  record_failure 'a/b' 'https://github.com/a/b' '' 'x' 'y'
) || {
  echo 'record_failure without a ledger must not fail' >&2
  exit 1
}

echo 'ok yarn-bump caller smoke'
