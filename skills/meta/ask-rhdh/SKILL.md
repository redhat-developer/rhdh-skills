---
name: ask-rhdh
description: Use when you don't know which RHDH skill fits — human wayfinder for the skills collection.
disable-model-invocation: true
compatibility: "No tools required. Reads the installed skill catalog and references/routes.md only."
license: Apache-2.0
allowed-tools: Bash(python:*) Bash(python3:*)
permissions:
  - file_read
  - file_write
metadata:
  author: Red Hat Developer Hub
  tags:
    - rhdh
    - routing
    - meta
---

# Ask RHDH

## Purpose

Turn an RHDH question into one precise model-skill invocation. This is a human entry point,
not a second discovery system: route by outcome and hand the request over intact.

## Instructions

1. Read `references/routes.md` — the generated table with one row per model-invoked skill.
2. Match the request to exactly one row by outcome, not by noun.
3. If the outcome is ambiguous, ask one question that separates the competing rows.
4. State the handoff in the conversation and invoke the selected model skill:

- **Domain** — the routing row that matched.
- **Outcome** — the observable result the user asked for.
- **Inputs** — the user's own wording, verbatim.
- **Constraints and approvals** — what the user has already ruled in or out.

The handoff stays in the conversation. The selected model skill owns everything the work produces.
State the request in the user's own words rather than translating it into filesystem paths or
implementation details.

Do not hand-edit the table: run `python scripts/render_routes.py --write` after a skill is added,
removed, or redescribed, and `--check` to detect drift. Harnesses that expose `run_script` can call
`run_script("scripts/render_routes.py", ["--check"])`; otherwise use the plain command. Paraphrasing
a skill here creates a competing inventory, which is what this table used to be.

## Examples

User: "link this PR to RHIDP-1234" → one row matches (`/rhdh-jira-link`). Reply with the matched
row, then hand off:

> Domain: /rhdh-jira-link. Outcome: the PR carries the Jira Web link and structured comment.
> Inputs: "link this PR to RHIDP-1234". Constraints: none stated. Invoking /rhdh-jira-link.

User: "can you fix the release?" → two rows compete. Ask the single disambiguating question
(release status, schedule, branch, or announce?) before invoking anything.

## Scripts

| Script | Purpose | Run |
|---|---|---|
| `scripts/render_routes.py` | Project the catalog onto `references/routes.md` | `python scripts/render_routes.py --write` or `--check` |

## Prerequisites

None to route. Regenerating the table needs Python 3 and a repository checkout — the renderer
reads the catalog bundled in the setup-rhdh-skills skill's assets.

## Error handling

Expected failures, all reported as JSON on stdout with exit code 2:

- **Catalog unreadable or malformed** — the renderer validates every model-invoked entry against the
  skill on disk; a catalog entry naming a missing `SKILL.md` fails the run. Fix the catalog entry or
  the skill directory named in the error, then rerun.
- **Invalid frontmatter on a listed skill** (no parseable description) — validation fails with the
  offending file path. Fix that skill's frontmatter; do not regenerate around it.
- **`references/routes.md` missing the generated markers** — restore the `BEGIN/END GENERATED ROUTES`
  block; the renderer will not rewrite an unmarked file.
- **`--check` exits 1** — the table drifted from the catalog; `--write` repairs it. Exit 0 means in
  sync. Anything else is an input failure, not drift.

## Troubleshooting

- **Two rows compete** — ask the one question that separates them; do not pick on noun match.
- **Route table looks stale** (a skill named but missing, or a new skill absent) — run
  `python scripts/render_routes.py --check`, then `--write`, and re-read `references/routes.md`.
- **Exit code 2 from the renderer** — its inputs are unreadable (catalog moved or markers
  missing); fix the path or markers rather than editing the table by hand.
- **Selected skill stops on a missing capability** — report the capability and the exact
  `/setup-rhdh-skills <route>` that supplies it.

## Limitations

- Human entry point only; the model never self-invokes it.
- Routes and reports; it changes nothing itself. Every write belongs to the selected skill and
  its own gates.
- The table covers model-invoked skills only. Human-invoked peers (`/setup-rhdh-skills`,
  `/clean-prose`) are not routed to, by design.

## Completion

Complete when exactly one row of the generated table has been named to the user, the handoff
repeats the request in the user's own words, and that skill has been invoked by name. When two rows
compete, ask the single disambiguating question and get its answer first. When the selected skill
stops because a capability is missing, complete only once that capability and the exact
`/setup-rhdh-skills <route>` supplying it have been reported. This skill routes and reports; it
changes nothing.
