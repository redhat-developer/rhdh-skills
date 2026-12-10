# Route Jira work to a team and components

Set the Team and Components fields on an RHDH workitem that is missing them.
Fill only what is empty — a field that is already set is reported as observed
and never overwritten. Accepts one or more issue keys from RHIDP, RHDHPLAN,
RHDHBUGS, or RHDHSUPP, or a JQL query selecting them.

Field IDs, adapter rules, and payload shapes are `/rhdh-jira-api`'s. This
workflow decides **what** to set; that skill defines **how**.

## Step 1 — Read the issue and find the gaps

```bash
acli jira workitem view ISSUE_KEY --fields "*all" --json
```

Team (`customfield_10001`) and components are dropped from the default field
set; `*all` is required, or use the host adapter's issue read with an evidence
view. Record the current Team and Components for every issue.

- Both set — nothing to do; report the observed values and stop.
- One missing — propose a fill for that field only.
- Both missing — route both in one pass; untriaged bugs usually arrive this way.

## Step 2 — Fetch the live catalogs from Jira

Never route from a remembered or documented list: components and teams drift,
and each project has a different component set.

Components, for the issue's own project:

```bash
acli jira project view --key PROJECT_KEY --json   # components[].name
```

Teams, through the host Atlassian adapter's team search with query `RHDH`
(omit the query to list every team). It returns display names and team IDs
together. `acli` has no team read and cannot set Team at all. Never guess a
team ID — if it is not in the search result, it does not get set.

## Step 3 — Match the owning team

Read the team ownership reference —
[Scrum Teams, Responsibilities, and Components](https://docs.google.com/document/d/10CQd0g4dxooYBXr7kuly9_s02wPCwq-s8YakZB5KPw8/edit?tab=t.0#heading=h.f7yi2is3yr1m)
— through the authenticated workspace adapter. It states each team's primary
responsibilities, repository ownership, and plugin ownership.

Matching order, first hit wins:

1. **Component set** — the team whose responsibilities own that component.
2. **Chained from parent** — the parent Feature or Epic's Team.
3. **Content match** — affected repositories and plugin names from the summary
   and description against the doc's repository and plugin ownership lists.
4. **Deterministic rules** — security and CVE work routes to the Security team
   and the Security component; documentation routes to the Documentation team
   and the Documentation component.

The doc's headings are working names ("Cope Team", "(Backend?) Plugins Team",
"UI Team"), not Jira display names. Resolve every match to a live team from
Step 2 ("RHDH Cope", "RHDH Plugins", "RHDH Frontend Plugins & UI"). When two
live teams plausibly match — `RHDH Plugins` versus `RHDH Dynamic Plugins` —
ask; do not pick between them.

## Step 4 — Pick the components

Follow the component inference in `/rhdh-jira-api`: inherit from the parent
first, then match summary and description keywords against the live component
list from Step 2. Validate every proposed name against **that project's**
list; when it does not exist there, propose the closest live match and say
what it replaces. Never create a component.

Documentation work keeps `Documentation` as the primary component and may
add **one** clarifying component when the summary and description name a
clear technical domain the docs describe (`Dynamic Plugins`, `Operator`,
`Helm Chart`, …), validated against the live list. The clarifying component
routes the technical review of the content; it never replaces
`Documentation`, and it is skipped when the domain is mixed or unclear.

## Step 5 — Confirm, then write through the gate

Show one proposal block per issue: current values, proposed Team (display
name and team ID) and Components, and the evidence line for each — which
responsibility, repository, or plugin row produced it. Never auto-set a field.

Both writes are external writes. Invoke `/mutation-gate` once with one row per
issue-field mapping, then apply. Set Team only through the authenticated host
adapter; Components can go in the same edit, or alone through `acli edit
--component`:

```json
{
  "fields": {
    "customfield_10001": {"id": "TEAM_ID"},
    "components": [{"name": "Catalog"}]
  }
}
```

## Step 6 — Read back and report

Read every changed issue back with `--fields "*all"` and report per issue and
per field: set and verified, skipped because already set, or failed with the
API's reason. A field the API could not read back is unretrieved, not empty.

## Failure handling

| Failure | Action |
|---|---|
| Team unmatched or ambiguous | Ask. Do not guess a team ID. |
| Proposed component not in the live project list | Suggest the closest live match; never create one. |
| Ownership doc unreachable | Say so; route from live team descriptions and the user's decision. |
| Host adapter unavailable | Name `/setup-rhdh-skills atlassian-mcp`; `acli` cannot set Team. |
| Issue fully routed already | Report observed values; no write. |
