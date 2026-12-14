#!/usr/bin/env bash
# Smoke tests for create-pr-mr.sh (no network).
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
SH="${ROOT}/scripts/create-pr-mr.sh"

bash -n "${SH}"
command -v shellcheck >/dev/null && shellcheck --severity=warning "${SH}"

out=$("${SH}" --help)
printf '%s\n' "${out}" | grep -q 'create-pr-mr.sh' || {
  echo "help missing usage" >&2
  exit 1
}
printf '%s\n' "${out}" | grep -q -- '--auto-merge' || {
  echo "help missing --auto-merge" >&2
  exit 1
}
printf '%s\n' "${out}" | grep -q -- '--no-auto-merge' || {
  echo "help missing --no-auto-merge" >&2
  exit 1
}

tmpdir=$(mktemp -d)
trap 'rm -rf "${tmpdir}"' EXIT
unset PI_MODEL PI_REASONING_LEVEL RHDH_ATTRIBUTION RHDH_ASSISTED_BY 2>/dev/null || true

# glab keyring token fallback: current glab prefixes status lines with "  ✓ ";
# the extractor must find the token in both shapes and ignore other lines.
awk '/^glab_token_from_status\(\) \{$/,/^\}$/' "${SH}" > "${tmpdir}/glab-fn.sh"
# shellcheck source=/dev/null disable=SC1091
source "${tmpdir}/glab-fn.sh"
tok=$(printf '  ✓ Token found in operating system keyring: -Fake.tok-42.0test\n' | glab_token_from_status)
[ "${tok}" = "-Fake.tok-42.0test" ] || { echo "prefixed keyring line not extracted" >&2; exit 1; }
tok=$(printf 'Token: -Fake.tok-42.0test\n' | glab_token_from_status)
[ "${tok}" = "-Fake.tok-42.0test" ] || { echo "plain Token line not extracted" >&2; exit 1; }
tok=$(printf '  ✓ Git operations for gitlab.cee.redhat.com configured to use ssh protocol.\n  ✓ Token found in operating system keyring: -Fake.tok-42.0test\n' | glab_token_from_status)
[ "${tok}" = "-Fake.tok-42.0test" ] || { echo "token after status lines not extracted" >&2; exit 1; }
tok=$(printf '  ✓ REST API Endpoint: https://gitlab.cee.redhat.com/api/v4/\n' | glab_token_from_status)
[ -z "${tok}" ] || { echo "non-token line extracted a token" >&2; exit 1; }

# Fixture parts. No test below repeats a literal attribution: edit a part and
# every case, including the commit trailer, follows.
f_tool='paseo'
f_agent='pi'
f_model='DeepSeek V4.1 Flash'
f_provider='EnMaaS'
f_level='off'
full_attribution="${f_tool} (${f_agent} + ${f_model} (${f_provider}), thinking: ${f_level})"
tool_attribution="${f_agent}"
# A commit may name less than the caller passes; only trailer presence counts.
commit_trailer="Assisted-By: ${f_tool} (${f_agent} + ${f_model})"
harness_model_dir='rits/deepseek-ai'
harness_model='DeepSeek-V4.1-Flash'
harness_trailer="Assisted-By: pi (${harness_model}, thinking: ${f_level})"

git init -q "${tmpdir}"
git -C "${tmpdir}" config user.email 'test@example.com'
git -C "${tmpdir}" config user.name 'test'
git -C "${tmpdir}" config commit.gpgsign false
git -C "${tmpdir}" remote add origin 'https://github.com/example/rhdh-plugins.git'
git -C "${tmpdir}" commit --allow-empty -q -m 'init' -m "${commit_trailer}"

run_dry() {
  "${SH}" --cwd "${tmpdir}" --base main --head chore/test --title 'chore: test' \
    --issue RHIDP-1 --dry-run "$@"
}

# Full payload: tool + agent + model + provider + thinking level.
dry=$(run_dry --attribution "${full_attribution}")
printf '%s\n' "${dry}" | grep -q 'title=chore: test \[main\]' || {
  echo "expected title suffix [main]" >&2
  exit 1
}
printf '%s\n' "${dry}" | grep -Fq 'Related Jira: [RHIDP-1](https://redhat.atlassian.net/browse/RHIDP-1)' || {
  echo "expected Markdown Jira link" >&2
  exit 1
}
printf '%s\n' "${dry}" | grep -Fxq "Assisted-By: ${full_attribution}" || {
  echo "expected full attribution payload" >&2
  exit 1
}

# Tool only: the payload is optional past the tool name.
printf '%s\n' "$(run_dry --attribution "${tool_attribution}")" | grep -Fxq "Assisted-By: ${tool_attribution}" || {
  echo "expected bare tool attribution" >&2
  exit 1
}

# A caller may send the whole line; Generated-by is still accepted on read.
printf '%s\n' "$(run_dry --attribution "Assisted-By: ${tool_attribution}")" | grep -Fxq "Assisted-By: ${tool_attribution}" || {
  echo "expected verbatim Assisted-By trailer" >&2
  exit 1
}
printf '%s\n' "$(run_dry --assisted-by "Generated-by: ${tool_attribution}")" | grep -Fxq "Generated-by: ${tool_attribution}" || {
  echo "expected Generated-by alias to pass through verbatim" >&2
  exit 1
}
printf '%s\n' "$(run_dry --attribution "${tool_attribution}")" | grep -c 'Assisted-By:' | grep -qx 1 || {
  echo "expected exactly one Assisted-By line" >&2
  exit 1
}

# No flag: fall back to the running harness identity instead of a placeholder.
printf '%s\n' "$(PI_MODEL="${harness_model_dir}/${harness_model}" PI_REASONING_LEVEL="${f_level}" run_dry)" \
  | grep -Fxq "${harness_trailer}" || {
  echo "expected harness-derived attribution" >&2
  exit 1
}

# Jira-less automation: no --issue opens with attribution only, no Jira line.
no_issue_dry=$("${SH}" --cwd "${tmpdir}" --base main --head chore/test --title 'chore: test' \
  --attribution "${full_attribution}" --dry-run)
if printf '%s\n' "${no_issue_dry}" | grep -Fq 'Related Jira:'; then
  echo "expected no Jira line without --issue" >&2
  exit 1
fi
printf '%s\n' "${no_issue_dry}" | grep -Fxq "Assisted-By: ${full_attribution}" || {
  echo "expected attribution without --issue" >&2
  exit 1
}

if "${SH}" --cwd "${tmpdir}" --base main --head chore/test --title 'chore: test' \
  --issue not-a-key --attribution "${full_attribution}" --dry-run >/dev/null 2>&1; then
  echo "expected malformed Jira issue to fail" >&2
  exit 1
fi

if run_dry >/dev/null 2>&1; then
  echo "expected missing attribution to fail" >&2
  exit 1
fi

if run_dry --attribution 'pi
injected' >/dev/null 2>&1; then
  echo "expected multiline attribution to fail" >&2
  exit 1
fi

# Commit without any attribution trailer is rejected.
git -C "${tmpdir}" commit --allow-empty -q -m 'no trailer'
if run_dry --attribution "${full_attribution}" >/dev/null 2>&1; then
  echo "expected missing commit trailer to fail" >&2
  exit 1
fi

# The Jira-link default must resolve in both layouts: the repo checkout
# (skills/ci/rhdh-pr-mr beside skills/jira/rhdh-jira-link) and the installed
# pack, which flattens both into one directory. The flat layout must never
# reach outside its own directory: a grouped sibling planted next to the
# pack (e.g. ~/.agents/jira/) is ignored.
resolve_fn=$(mktemp)
sed -n '/^resolve_jira_link_scripts()/,/^}/p' "${SH}" > "${resolve_fn}"
flatroot=$(mktemp -d)
mkdir -p "${flatroot}/skills/rhdh-pr-mr/scripts" \
         "${flatroot}/skills/rhdh-jira-link/scripts" \
         "${flatroot}/jira/rhdh-jira-link/scripts"
touch "${flatroot}/skills/rhdh-jira-link/scripts/link-pr-mr.js" \
      "${flatroot}/jira/rhdh-jira-link/scripts/link-pr-mr.js"
resolved=$(FN="${resolve_fn}" SKILL_ROOT="${flatroot}/skills/rhdh-pr-mr" \
  bash -c 'set -eu; . "${FN}"; resolve_jira_link_scripts') || {
  echo "flat-pack sibling not resolved" >&2
  exit 1
}
[ "${resolved}" = "${flatroot}/skills/rhdh-jira-link/scripts" ] || {
  echo "flat pack reached outside its directory: ${resolved}" >&2
  exit 1
}
# A flat pack without its sibling stays unresolved even when a grouped
# sibling exists one level up — the probe is layout-gated, not existence-gated.
noroot=$(mktemp -d)
mkdir -p "${noroot}/skills/rhdh-pr-mr/scripts" \
         "${noroot}/jira/rhdh-jira-link/scripts"
touch "${noroot}/jira/rhdh-jira-link/scripts/link-pr-mr.js"
resolved=$(FN="${resolve_fn}" SKILL_ROOT="${noroot}/skills/rhdh-pr-mr" \
  bash -c 'set -eu; . "${FN}"; resolve_jira_link_scripts || echo UNRESOLVED')
[ "${resolved}" = "UNRESOLVED" ] || {
  echo "flat pack resolved a planted grouped sibling: ${resolved}" >&2
  exit 1
}
resolved=$(FN="${resolve_fn}" SKILL_ROOT="${ROOT}" \
  bash -c 'set -eu; . "${FN}"; resolve_jira_link_scripts') || {
  echo "repo-layout sibling not resolved" >&2
  exit 1
}
# From the repo checkout this is the grouped sibling; from a flat installed
# pack (running the pack's own copy) it is the flat sibling. Both are the
# real skill directory — anything else is a misresolution.
expected_grouped=$(cd "${ROOT}/../.." && cd jira/rhdh-jira-link/scripts 2>/dev/null && pwd || true)
expected_flat=$(cd "${ROOT}/.." && cd rhdh-jira-link/scripts 2>/dev/null && pwd || true)
case "${resolved}" in
  "${expected_grouped}"|"${expected_flat}") ;;
  *)
    echo "unexpected sibling resolution: ${resolved}" >&2
    exit 1
    ;;
esac

# The head branch is checked out, never reset: standing on an unrelated
# branch while invoking the script must not rewrite the head branch's tip
# (the checkout -B footgun), and a missing branch is created from HEAD.
guard_fn=$(mktemp)
sed -n '/^checkout_head_branch()/,/^}/p' "${SH}" > "${guard_fn}"
git -C "${tmpdir}" checkout -q -b chore/guard-tip
git -C "${tmpdir}" commit --allow-empty -q -m 'guard' -m "${commit_trailer}"
guard_tip=$(git -C "${tmpdir}" rev-parse HEAD)
git -C "${tmpdir}" checkout -q -b unrelated-branch
git -C "${tmpdir}" commit --allow-empty -q -m 'unrelated' -m "${commit_trailer}"
(
  cd "${tmpdir}"
  FN="${guard_fn}" bash -c 'set -eu; . "${FN}"; checkout_head_branch chore/guard-tip'
) || {
  echo "expected checkout_head_branch to check out the existing branch" >&2
  exit 1
}
[ "$(git -C "${tmpdir}" rev-parse refs/heads/chore/guard-tip)" = "${guard_tip}" ] || {
  echo "existing head branch was reset to the caller's checkout" >&2
  exit 1
}
[ "$(git -C "${tmpdir}" rev-parse HEAD)" = "${guard_tip}" ] || {
  echo "expected HEAD on the head branch after checkout" >&2
  exit 1
}
(
  cd "${tmpdir}"
  FN="${guard_fn}" bash -c 'set -eu; . "${FN}"; checkout_head_branch brand-new-branch'
) || {
  echo "expected checkout_head_branch to create a missing branch" >&2
  exit 1
}
[ "$(git -C "${tmpdir}" rev-parse refs/heads/brand-new-branch)" = "${guard_tip}" ] || {
  echo "missing branch was not created from the current HEAD" >&2
  exit 1
}

echo "ok create-pr-mr smoke"
