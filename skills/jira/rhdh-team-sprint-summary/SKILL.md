---
name: rhdh-team-sprint-summary
description: >-
  Builds the sprint report-out ("grill") deck input: a high-level list of
  completed or significantly advanced RHDH issues for one team or one person's
  email, from Jira RHIDP, RHDHBUGS, and RHDHPLAN, grouped into the five deck
  slides — Upstream (Backstage, community plugins), Product (RHDH, RHDH
  plugins), Downstream (Productization), Releases completed this sprint, and
  Next sprint — as tab-separated blocks pasteable into a Google Sheets slide
  table. Use for "grill me", "sprint grill", "prep the grill deck", "sprint
  summary slides", "report-out deck", or "what did I finish this sprint for
  the slides". Committed-vs-completed metrics, velocity, and the demo
  checklist are /rhdh-jira-sprint-report; this skill produces the issue list,
  not the numbers.
compatibility: "acli on PATH with a Jira session; Python 3.9+ and uv."
---

# Sprint summary for the report-out deck

Produce the five-slide sprint deck content from Jira, one pasteable
tab-separated table per slide. Read-only.

## Route

Load `workflows/grill.md`. Run it any time during or after a sprint to fill
the report-out slides for a team or a person.

## Inputs

1. **Person and/or team** — an email (`nboldt@redhat.com`), a team name
   (`COPE` or `RHDH COPE`), or both. Email only: derive the team and active
   sprint from the person's open-sprint issues.
2. **Sprint** — `RHDH COPE 3301` or `3301`. Default: the current sprint,
   announced with team and dates so the user can cancel and override.

## Boundary with the neighbouring skills

- Committed vs completed points, velocity, demo checklist —
  `/rhdh-jira-sprint-report`. This skill lists the work; it does not count it.
- JQL mechanics, board IDs, `acli` flags, custom field IDs — `/rhdh-jira-api`.
- Team IDs for the `Team[Team]` clause — `/rhdh-release-teams`.
- Planning the next sprint — `/rhdh-jira-sprint-plan`.

## Completion

Complete when the output has one table per slide with every issue placed in
exactly one slide, states the JQL and sprint window behind each table, says
whether any search was truncated, and flags issues that could not be
classified confidently rather than guessing silently.
