# Sprint summary workflow

Fill the five report-out slides — Upstream, Product, Downstream, Releases
completed, Next sprint — from Jira for one team or one person.

Read-only. `/rhdh-jira-api` owns `acli` usage; this workflow only drives it.

## Input

1. **Person and/or team** — an email (`nboldt@redhat.com`), a team name
   (`COPE` or `RHDH COPE`), or both.
2. **Sprint** — optional: `RHDH COPE 3301` or `3301`. Default: current.

## Step 0 — Email only: derive team and sprint from Jira

When the input is only an email, the team is unknown. Find it from the
person's live work:

```jql
project in (RHIDP, RHDHBUGS, RHDHPLAN)
and assignee = "<email>"
and sprint in openSprints()
```

Read the `Team` field and sprint names from the results and pick the sprint
matching that team. Multiple teams in the result: ask the user which one.
Nothing in an open sprint: fall back to resolved issues updated in the last
3 weeks and read the Team from those. Still ambiguous: ask.

## Step 1 — Resolve the sprint

Announce the resolved sprint before running anything heavy, so the user can
cancel and override:

> Using sprint **RHDH COPE 3301** (2026-11-25 .. 2026-12-15).

```bash
uv run scripts/sprint_summary.py --team "RHDH COPE" --sprint 3301 --assignee user@redhat.com
```

`--team` accepts `COPE` or `RHDH COPE`; `--sprint` accepts `3301` or the full
name `RHDH COPE 3301`. Omit `--sprint` to default to the current one (the
script marks it as defaulted). Both a person and a team given: filter by
both. Team-wide instead of one person: resolve the team UUID via
`/rhdh-release-teams` or `/rhdh-jira-api`, then pass `--team-id <uuid>`
instead of `--assignee`.

The default query returns **completed issues only** (`resolution is not
empty`). WIP items — anything unresolved, including Review and Refinement —
are omitted unless the user asks for them; then pass `--include-wip`, which
adds `or updated >= -21d` to pick up issues significantly advanced within
the sprint.

The script derives the 4-digit sprint number from the 3-week anchor
(3301 = 2026-11-25 → 2026-12-15) and prints both JQL queries: the completed
query for this sprint and the WIP query for the next.

## Step 2 — Verify the sprint name against the board

The anchor math is a guess; the board is the truth. Get the board ID from
`/rhdh-jira-api` (e.g. RHDH Cope = 11374), then:

```bash
acli jira board list-sprints --id 11374 --state active --json
```

If the active sprint name differs from the computed one, use the board's name
and note the drift — the anchor in `scripts/sprint_summary.py` needs updating,
but do not edit it mid-run; finish the report with the board's numbers.
A one-day start/end difference is not drift: the board renders dates in UTC,
so `11-26` on the board is `11-25` locally. Only a different sprint name or
number means the anchor is stale.

## Step 3 — Run the queries

```bash
acli jira workitem search --jql "<jql from step 1>" \
  --fields "key,summary,status,issuetype,labels" \
  --paginate --json
```

`--fields` rejects `components`, `fixVersions`, `updated`, `resolution`, and
`sprint`. Enrich through `/rhdh-jira-api` instead — one `acli view` per issue,
which also yields `team` for step 0:

```bash
python <rhdh-jira-api>/scripts/parse_issues.py --enrich --json \
  -s key,summary,status,issuetype,components,fix_versions,updated,team
```

A resolved status (`Closed`, `Release Pending`) marks completed. With
`--include-wip`, unresolved issues updated within the sprint are
"significantly advanced": keep them and mark each row `(WIP)`.

Run the next-sprint WIP query the same way (no enrichment needed — key,
summary, status are enough). The next-sprint query is inherently WIP; the
`--include-wip` choice does not change it.

Note whether `--paginate` hit its limit; say so in the output if it did.

## Step 4 — Classify each issue into a slide

Default mapping — apply in this order, first match wins:

| Order | Slide | Signal |
|---|---|---|
| 1 | Releases completed | Issue is resolved AND its summary names a concrete release — `release x.y.z` ("RHDH 2.1.0 Release" RHIDP-13854, "RHDH 1.10.9 Release" RHIDP-19187). WIP release issues and `Release`-component engineering work classify normally below |
| 2 | Upstream | Summary starts with `Upstream:` / `[Upstream` |
| 3 | Downstream | Productization: `Overlay`, `Build`, `RHEL`, plugin-catalog, Konflux pipelines, packaging, image builds |
| 4 | Upstream | `Upstream & Community` component and no Downstream component; upstream PR links, `backstage` / `community` components or labels |
| 5 | Product | RHDH hub/core and rhdh-plugins work: plugin components, `Dynamic Plugins`, `Catalog`, `Authentication`, `Helm Chart`, `Operator` — and everything else |
| — | Next sprint | Unresolved WIP already in the next sprint, plus upcoming releases (unshipped fixVersions in flight) |

Gotcha: children inherit the parent Epic's full component list, so one issue
can carry `Build`, `Overlay`, `Release`, `Team Operations`, and
`Upstream & Community` all at once. That is why `Upstream & Community` only
wins at order 4 — a summary prefix beats components, and Downstream
components beat `Upstream & Community`. Trust components only when they are
few and specific.

Rules:

- Every issue from the completed-or-advanced query lands in exactly one of
  the first four slides.
- An issue that maps to two slides (e.g. an upstream fix that also shipped an
  RHDH release) goes in the more surprising one and is mentioned in the other.
- Unclassifiable after reading the issue: put it in the closest slide and
  flag it in the caveats line. Never drop it silently.

"Significantly advanced" means: not resolved, but updated within the sprint.
List those with their status, not as completed.

## Step 5 — Emit the slide content

One bulleted list per slide, in deck order — a slide with no rows is omitted
entirely:

```
## Upstream (Backstage, community plugins)
* One-line summary (RHIDP-1234)

## Downstream (Productization)
* Another summary (RHDHBUGS-4119)

## Next sprint (3302, 2026-12-16 → 2027-01-05)
* Interesting WIP item (RHIDP-5555)
```

Row format is `* summary (KEY)` — no status column; the deck is high-level.
End each slide's list with the bullet count in parentheses on its own line,
e.g. `(19)`. Keep summaries to one line. Slides 1–4 list completed issues by
default; WIP rows (marked `(WIP)` before the summary) appear only when the
user asked for them via `--include-wip`. For the Releases slide, one bullet
per release, `RHDH 1.10.4 GA 2026-12-02 (RHIDP-9876)`. For Next sprint, only
the issues worth naming out loud, not everything unresolved — and sort them by
status in workflow order: New, To Do, Refinement, In Progress, Review;
statuses outside that list sort last, then by key.

End with:

1. The JQL and sprint window behind the lists.
2. Truncation status of each search.
3. Caveats: unclassifiable issues, work Jira does not track (code review,
   docs, support, meetings), and any anchor-vs-board drift from step 2.

## Error handling

| Error | Action |
|---|---|
| Sprint name not found on the board | Use the board's active sprint name; note the drift |
| Empty result for the person | Ask whether the email is right; suggest the team-wide query |
| `acli` not authenticated | Point at `/rhdh-jira-api` auth; stop |
| No active sprint (between sprints) | Compute the next sprint number and report on the just-closed one |
