---
name: rhdh-docs-plan-alignment
description: >-
  Reports how the RHDH Documentation team's plan aligns with engineering
  commitments for one RHDH release, from Jira RHDHPLAN and RHIDP. For every
  in-plan Feature (fix version X.Y.0) carrying the Documentation component,
  surfaces doc-impacted Features with no docs work underneath, docs epics and
  issues that exist but carry neither the must-have nor nice-to-have label the
  docs team uses to mark plan scope, docs-team Features stuck on the
  rhdh-X.Y-candidate label without a fix version, and labeled docs issues
  attached to nothing in the plan. Every row shows priority, status, and parent
  Feature, and the report ends with the docs team's in-scope must-have and
  nice-to-have issues. Resolved and dropped issues are excluded; completed
  docs work still counts as engagement. Use for "docs plan for 2.2", "what
  did docs miss in 2.2",
  "docs eng alignment for 2.2", "documentation coverage of the release plan",
  "did docs scope every feature in 2.2". Read-only.
compatibility: "Python 3.9+ and uv; acli with a Jira session."
---

# RHDH docs plan alignment

Answer "does the docs team's plan line up with what engineering committed to
for this release" with a forensics report: the features where docs impact is
expected but no scoped docs work exists, the docs work that exists but was
never marked in or out of plan, and the docs work that escaped the plan
entirely — every row naming its Jira issue, priority, status, and parent
Feature. Read-only: this skill never edits Jira and never posts anything.

## Route

Load `workflows/alignment.md`. It maps each report section to what
`scripts/alignment.py` computed and carries the narration rules the CLI
output does not explain on its own — what a gap usually means, and how to
speak about priorities and unverified reads.

## Boundary with the neighbouring skills

- Overall release status and Feature readiness scoring is
  `/rhdh-release-status`. That skill flags a missing Documentation component
  in passing; this skill does the full docs-plan forensics behind that flag.
- Generating documentation content for a Feature is `/rhdh-feature-docs`.
- Reading a single issue, board, or sprint is `/rhdh-jira-api`; any Jira
  write is `/rhdh-jira-update`.
- Whether an engineering team can fit its candidate Features through Code
  Freeze is `/rhdh-release-capacity-plan`. This skill watches only the docs
  team's own candidates as a backstop.

## Completion

Complete when every section states the count behind it, carries the Jira
search link that re-runs its population query, every row links its Jira
issue and names its parent Feature, the answer says when the data was read,
and the caveats from the CLI output — truncated counts, depth-capped walks,
unreadable issues, unset priorities, subtree issues whose Team is unset —
are carried into the answer rather than dropped.
