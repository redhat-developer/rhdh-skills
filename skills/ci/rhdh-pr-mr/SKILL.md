---
name: rhdh-pr-mr
description: >-
  Pushes a topic branch and opens a GitHub pull request or GitLab CEE merge
  request for CI and agent automation after validating AI/tool attribution,
  adding a linked Jira issue (when one is given) to its description and linking
  Jira via /rhdh-jira-link. Use for "open a PR", "create the merge request",
  "push and open PR/MR after a yarn or base-image bump", or when another CI
  skill needs a shared opener. Not for plugin changeset publish
  (/rhdh-pr-create) and not a replacement for midstream createPR.sh inside
  updateBaseImages.sh.
compatibility: "bash, git, jq, curl; gh for GitHub; PRIVATE_TOKEN for GitLab CEE (falls back to the host's stored glab login); JIRA_API_TOKEN when linking."
metadata:
  author: Red Hat Developer Hub
  tags:
    - ci
    - github
    - gitlab
    - pull-request
    - merge-request
    - jira
allowed-tools: Bash(git:*) Bash(gh:*) Bash(glab:*) Bash(curl:*) Bash(jq:*)
permissions:
  - network
  - env
---

# RHDH PR / MR opener

## Purpose

Push a topic branch and open a GitHub pull request or GitLab CEE merge request
for CI and agent automation: validate the AI/tool attribution trailer, add a
linked Jira issue to the description when one is given, and link Jira via
`/rhdh-jira-link` after opening. The caller owns the commit and the
`/mutation-gate` approval when an agent is driving; weekly bots may call the
script unattended.

Not this skill: plugin changeset publish (`/rhdh-pr-create`), and the midstream
dist-git PR flow that updateBaseImages.sh drives (stays there until a later
migration).

## Instructions

1. Resolve `SKILL_DIR` to this skill directory (where SKILL.md lives).
2. Add an `Assisted-By:` trailer to the commit naming what produced the change
   (see [Attribution](#attribution)).
3. Resolve the Jira key from the conversation when one is tracked, and pass it;
   never invent one.
4. Follow `/mutation-gate` for push + open (+ Jira link when an issue is passed).
5. Invoke this skill by name (or run the script path when already inside a
   skill clone), passing `--attribution` and `--issue` when one is tracked.
   Run [scripts/create-pr-mr.sh](scripts/create-pr-mr.sh) through the
   harness's `run_script`/Bash tool with the flags from [Script](#script).
6. Report the `url:` line from the script output.

## Prerequisites

- `bash`, `git`, `jq`, `curl` on PATH.
- GitHub: `gh` authenticated, or `GITHUB_TOKEN` in the environment.
- GitLab CEE: `PRIVATE_API_TOKEN` or `PRIVATE_TOKEN` in the environment, or an
  authenticated `glab` login for the host.
- Jira linking (only when `--issue` is passed): `JIRA_API_TOKEN` and
  `JIRA_EMAIL` in the environment.
- A topic branch whose latest commit carries an attribution trailer, and a
  body file (or `--body`) for the description. The branch must already exist
  and hold the commits to publish: the script checks it out as-is and never
  resets it. Run it from a checkout where the branch exists (typically with
  the branch checked out); a branch that does not exist locally is created
  from the current HEAD — the commit-the-caller-just-made flow.

## Scripts

| Script | Purpose |
| --- | --- |
| [scripts/create-pr-mr.sh](scripts/create-pr-mr.sh) | Push the topic branch rebased to the tip and open the PR/MR; verify the attribution trailer; add Jira metadata and link when `--issue` is given. |
| [tests/smoke.sh](tests/smoke.sh) | Offline smoke tests: `bash -n`, shellcheck, dry-run flag handling, attribution and Jira-link resolution in both pack layouts. |

## Script

Run [scripts/create-pr-mr.sh](scripts/create-pr-mr.sh):

```bash
"$SKILL_DIR/scripts/create-pr-mr.sh" \
  --cwd /path/to/checkout \
  --base main \
  --head chore/my-topic \
  --title 'chore: short summary' \
  --body-file /tmp/body.md \
  [--issue RHIDP-12345] \
  --attribution '<tool> (<agent> + <model> (<provider>), thinking: <level>)' \
  [--label ok-to-test] \
  [--dry-run]
```

Default is `--no-open` (no browser). Pass `--open` only for interactive agent
runs. `GITLAB_PIPELINE=true` forces no browser.

The script appends ` [<base>]` to `--title` when that suffix is missing,
including for `main` (`chore: short summary` becomes
`chore: short summary [main]`). A title that already ends with the base branch
is left as-is.

Before pushing, the script verifies that the latest commit carries an
attribution trailer, always opens rebased to the tip — it fetches the remote
topic branch and the target branch from `origin` (or `upstream` when origin is
a fork), rebases onto both, and refuses to push a HEAD still behind the base
tip — and after a rebase that rewrote an already-pushed branch it makes a
single lease-pinned push; a first push stays a normal `git push -u`. A
conflicted rebase aborts and fails loudly.

GitLab MRs set `remove_source_branch: true` so merging deletes the topic
branch. Stdout includes `url: …`. Exit 0 if a PR/MR already exists for
`--head`.

## Attribution

Resolve the `--attribution` value from the current work, filling in whatever
is known and stopping there:

| Known | Value |
| --- | --- |
| tool + agent + model + provider + thinking | `paseo (pi + DeepSeek V4.1 Flash (EnMaaS), thinking: off)` |
| tool + model + thinking | `pi (GLM 5.3, thinking: high)` |
| tool only | `pi` |

- **Tool** is where the agent ran: `paseo`, `pi`, `cursor`, a CI bot script.
- **Agent, provider, thinking level** are optional and go in that order;
  `thinking:` is a labelled field, not a third model word.
- **Never guess and never emit a placeholder.** A missing model is dropped, not
  filled with a stand-in string that the next agent will copy verbatim. No
  `Unknown AI`, no invented version numbers, no borrowed IDE name.
- If `--attribution` is omitted, the script falls back to `PI_MODEL` and
  `PI_REASONING_LEVEL` (`pi (<model>, thinking: <level>)`) before failing.
- The trailer key written is `Assisted-By:`; `Generated-by:` is accepted on
  read, so older callers and existing commits keep working. A value that
  already starts with either key is used verbatim.
- `--assisted-by` and `RHDH_ASSISTED_BY` remain accepted as aliases of
  `--attribution` and `RHDH_ATTRIBUTION`.

The commit trailer and the `--attribution` value do not have to match, so a
caller can pass less detail than the commit has. The script adds the resolved
line (when the description has none) and
`Related Jira: [KEY](https://redhat.atlassian.net/browse/KEY)` to the PR/MR
description.

## Jira

| Condition | Behavior |
| --- | --- |
| `--issue KEY` or `JIRA_ISSUE` set + `JIRA_API_TOKEN` | Add the linked issue to the description, then invoke `/rhdh-jira-link` (`link-pr-mr.js link`). The Jira comment links the PR/MR title (`repo #id: title [base]` for GitHub PRs, `repo !id: title [base]` for GitLab MRs) to the URL (plus optional Adjusted fields). |
| Issue set but no token / missing link script | The linked description remains; warn that the Jira backlink was skipped. |
| No issue given | Open with attribution only; skip the `Related Jira:` line and backlink (Jira-less automation, e.g. the GitLab weekly-maintenance yarn bump). |

Override the link scripts directory with `RHDH_JIRA_LINK_SCRIPTS` when the
sibling skill is not next to this one in the pack checkout. The default
resolves both the repo checkout layout and the flat installed pack.

### Jira comments are ADF, never plaintext

When a run of this skill posts a Jira comment by hand (`acli jira workitem
comment create` / `update`) — a fix-up note the linker does not cover, extra
context beyond the structured link comment — always send Atlassian Document
Format with `--body-adf <file.json>`, never `--body` / `--body-file` plaintext.
Jira renders plaintext comments verbatim: `h3.`, `*bold*`, and `||table||`
wiki markup all appear as literal characters and the comment collapses into
one unformatted blob. Build the payload from ADF nodes (`heading`, `paragraph`,
`table` with `tableHeader`/`tableCell` rows, `strong` and `code` marks), and
re-read the comment after posting to confirm it rendered. The same rule holds
for any `acli` Jira comment call; command details live in `/rhdh-jira-api`
(references/acli-commands.md, Comment section).

## Tests

[tests/smoke.sh](tests/smoke.sh) runs `bash -n`, shellcheck, and dry-run cases
with no network:

```bash
bash tests/smoke.sh
```

## Troubleshooting

- `missing attribution` — the latest commit has no `Assisted-By:`/`Generated-by:`
  trailer; amend the commit message or pass `--attribution`.
- `refuses to push ... behind` — the rebase onto the base tip did not land;
  rebase manually, resolve, and re-run.
- `[WARN] rhdh-jira-link script missing` — the sibling skill was not found next
  to this one; set `RHDH_JIRA_LINK_SCRIPTS` to its scripts directory.
- `[WARN] JIRA_API_TOKEN unset` — the PR/MR still opens; the Jira backlink is
  skipped. Re-run the linker with the token set.

## Limitations

- One PR/MR per `--head` branch; an existing PR/MR for the branch is reused,
  not updated beyond the description metadata.
- No fork-PR authoring: pushes go to `origin` (or `upstream` when origin is a
  fork that lacks the target branch).
- Jira linking covers one `--issue` key per run.

## Completion

Done when the topic branch is pushed; the latest commit and PR/MR description
carry an attribution trailer whose payload names every part that was actually
known; when an issue key was given the description contains the Markdown Jira
link and a Jira Web link was updated or its missing credential was reported;
and a GitLab MR is configured to delete its source branch after merge.
