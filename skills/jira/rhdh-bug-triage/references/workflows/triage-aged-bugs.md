# Triage, step by step

This is an **agent workflow**: the scripts gather and check, but the
investigators (one fresh agent per bug) do the thinking. Every picked bug
continues through local verification, a reviewable outcome and an exact draft comment, then the delivery stage — the ADF comment, the planned labels and the Review handoff — with each external write approved first through `/mutation-gate`. When the prompt asks for dry-run or read-only mode, the run stops at local previews and nothing is ever written to Jira.

Run the commands from the installed skill directory and keep everything in
one private run folder. In the examples, `$CURRENT_RELEASE` is the release
version you verified below, `$RELEASE_EVIDENCE_URL` the web link that proves
it shipped, and `$JQL` the search you actually chose. They are placeholders,
not defaults.

## 1. Check the release and the reading tools

Use `/rhdh-context` to find the released product version under review and
its repositories. Then read the official release record yourself — the
context skill's cached table or a repository tag can be wrong or stale, and
neither alone proves the product actually shipped. If you cannot establish
what shipped, stop; do not guess. Write down where you verified it and when.
`--release-evidence` records the link; the tool does not open it for you.

Use `/rhdh-jira-api` for authenticated Jira reading. Credentials stay inside
its adapter. If reading is broken, that is a job for `/setup-rhdh-skills`,
not for this workflow.

```bash
python3 scripts/triage.py check --json
python3 scripts/triage.py fetch --jql "$JQL" --out export.json
```

`fetch` runs a search and then reads every issue in full. Check that
descriptions, comments and the customer fields actually arrived. If a
history cannot be paged completely, record that gap instead of pretending it
is complete. A ready-made export also works; say how old it is. When the
Jira adapter returns the names of the tenant's custom fields, save that
ID-to-name map and pass `--field-names tenant-fields.json` to `fetch`. Never
invent field IDs.

## 2. Pick the bugs, and keep a list to compare against

An example search:

```jql
project = RHDHBUGS AND issuetype = Bug AND statusCategory != Done
AND labels = "rhdh-auto-triage-candidate" AND labels NOT IN ("rhdh-bug-triaged")
```

The query keeps every eligible bug — eligibility is opt-in, so only bugs
carrying the `rhdh-auto-triage-candidate` label match; the selection applies
the priority order locally, so the fetch needs no particular ordering:

- `RHDH-Customer`-labelled bugs first, oldest first;
- then non-customer bugs with a Blocker, Critical or Major priority, newest first;
- then the rest, oldest first. Ties break by Jira key.

Include customer-related issues in this query.

```bash
python3 scripts/triage.py select --input export.json \
  --current-release "$CURRENT_RELEASE" --scope all-open --out sample.json
```

- Select the five bugs first in the priority order: `RHDH-Customer`-labelled bugs oldest first, then non-customer Blocker/Critical/Major bugs newest first, then everything else oldest first — including assigned bugs. Only bugs carrying the `rhdh-auto-triage-candidate` label are eligible (the opt-in gate); operator-named controls bypass it. Skip Done and previously labelled bugs. An offline export with an unreadable creation date sorts after dated bugs within its tier.
- Use `--all` for every eligible issue in a supplied batch export.

Then build the comparison list — the open **and closed** bugs we will search
for duplicates and fixes. Searching only open, only aged bugs is not a real
duplicate search:

```bash
python3 scripts/triage.py backlog --out backlog.json \
  --search-jql 'project = RHDHBUGS AND statusCategory != Done' \
  --search-jql 'project = RHDHBUGS AND statusCategory = Done AND fixVersion IS EMPTY' \
  --full-jql 'project = RHDHBUGS AND statusCategory = Done AND fixVersion IS NOT EMPTY'
```

The `--search-jql` parts are fast and cover whole partitions, but their
records have no dates, links or fix versions — good for finding leads, not
for proving anything. The `--full-jql` part fully reads its bugs (that is
where dates, links and fix versions come from); add it for the closed,
fix-versioned bugs when fixes matter to you, because full reads cost time.
The parts must not overlap. When a lead looks promising, read that bug in
full before drawing any conclusion.

## 3. Gather leads, then write one brief per bug

```bash
python3 scripts/triage.py collect --input export.json --sample sample.json \
  --backlog backlog.json --out evidence --gh \
  --repo owner/product-repo --repo owner/docs-repo
```

Pass the repositories that `/rhdh-context` resolved, repeating `--repo`.
Without `--gh`, collection reads only the local cache — that is **not** a
GitHub search. Keep the failures, rate limits and never-run searches; a
failed search is not "nothing found". Add `--jira-search --max-queries 4
--query-limit 20 --hydrate-limit 10` to also run the planned Jira searches
(those limits are per bug). Leads are leads; they are never verdicts.

Use `/rhdh-forge` read-only to open the actual PRs and commits, read the
diffs, and check what release a fix really shipped in. Search the bug key,
the keys it links to, the symptoms, and the promising candidates from the
list. Read the URLs hidden inside links and inline cards too. Finding
nothing does not prove there is no fix. See
[evidence sources](../evidence-sources.md).

Then give each investigator its own small file, instead of the whole export:

```bash
python3 scripts/triage.py brief --input export.json --sample sample.json \
  --evidence evidence --out briefs
python3 scripts/triage.py template --sample sample.json --out assessments
```

## 4. The investigator team: one bug, one fresh agent, no shortcuts

Spawn one investigator per picked bug — the host's subagent capability, or
separate sessions if there is none. Each investigator reads only its own
brief (`briefs/KEY.md`) and the sources it cites, and writes one filled-in
`assessments/KEY.json`. Investigators do not read each other's conclusions;
that independence is what makes their reviews and their disagreements mean
something.

Each investigator owns the whole question for its bug, stopping before any
code is written:

- Rebuild the failure from the report and discussion, then trace it in the
  release's own sources. Record the method, outcome, exact release and links
  in `validation` — or state exactly what is still unknown.
- Follow [bug verification](../bug-verification.md) for every kind
  of bug: frontend, backend, configuration, docs, dependencies, installation.
  Record the checks in `investigation`. For each new assessment, set
  `investigation.classification` with `kind`, `basis`, and an evidence `ref`.
  Compare the reporter’s expected behavior with the documented contract and comments.
  Use `bug` for a defect, `feature` for new behavior, `task` for operational work,
  or `uncertain` when the evidence cannot distinguish them. For a real defect with
  an additional feature request, keep the defect classified as a bug and record
  the separate capability in the follow-through result. Route feature, task and
  uncertain classifications to the triage owner for human review.
- Compare the bug against its duplicate and related candidates; record the
  comparisons in `comparisons`, citing both tickets.
- Write a `fixPlan`: what a fix would change, where it would land, how big
  it is. Resolution-only verdicts describe the action instead (complexity
  `none`).

**Settle unknowns before writing them down.** If a check or the verdict is
heading for unknown/unclear, first try the missing check read-only — nightly
test results on the public web, deeper digging into vendored or built code,
package registries, release records. Only write "unknown" when that evidence
genuinely does not exist, and say what was tried. An open ticket, an old
version number, an empty fix field or a search that found no fix still never
justify "still valid".

A specialist like `/rhdh-plugin-bug-fix` may help if used
**inspection-only** during investigation. Never provision a cluster. Use release source,
regression tests and existing evidence to establish the cause. Follow the local
fix preparation workflow for a supported patch — subject to relevant
validation — and link its proposal in the draft; in triage-only mode,
stop at the fix plan without preparing a patch or PR proposal.
When only existing-cluster observations can settle the issue, use the blocked
`clusterVerification` handoff described in SKILL.md.

For duplicate and already-fixed verdicts, get two genuinely independent
reviews: fresh contexts that see the evidence but not each other's
conclusion. The reviewer must be a different agent from the investigator.
Save each review's reasoning, citations and where it ran. `independentPasses:
2` with `agree: true` summarizes work that actually happened; copied numbers
or a "second opinion" from the same context don't count. If the reviews
disagree, keep the disagreement and stay uncertain.

## 5. Check the paperwork, then preview every draft

```bash
python3 scripts/triage.py run --input export.json --sample sample.json \
  --assessments assessments --backlog backlog.json --evidence evidence \
  --out review --current-release "$CURRENT_RELEASE" \
  --release-evidence "$RELEASE_EVIDENCE_URL" \
  --feature-freeze "$FEATURE_FREEZE" --code-freeze "$CODE_FREEZE" \
  --require-investigation --require-fix-plan
```

`--feature-freeze` and `--code-freeze` (both `YYYY-MM-DD`, from the release
schedule) are optional but expected in a scheduled run; they are recorded in
`audit/release.md` and `audit/manifest.json`. During Code Freeze a
Blocker/Critical customer-facing bug is still investigated, fixed locally and
proposed automatically — the freeze never suppresses the fix. Landing the
cherry-pick still needs Release Manager and PM approval; the draft records
that, and no gate in this skill enforces or refuses it.

Use a fresh output directory; a non-empty one is refused so stale drafts can
never survive. Missing assessments, unfilled verdicts or broken inputs stop
the run — do not manufacture an "unclear" just to get exit code 0.
`--require-investigation` refuses assessments whose checks were not actually
done; `--require-fix-plan` refuses ones without a fix plan. `template` writes
empty shells, and those shells are exactly what both flags refuse: fill every
field before the first strict run. A blocked investigation needs one unknown
check and a sentence on what is missing, and stays visibly blocked.

The run writes a phased root. `01-triage/` contains the decision page
(`START-HERE.md`), one exact draft per bug under `comments/`, and the
selection, release record, method, per-bug proof, assessments and machine
record under `audit/`. `02-fixes/` contains `README.md`,
`AUDIT.md`, and one case folder per finding under its outcome:
`pull-requests/` (including documentation), `new-bugs/`, `resolution/` or `blocked/`. Each case starts with a plan. Local fix events add the verified patches and backport decisions.
`audit/packets.json` carries the machine record plus a `meta` block (which
inputs, which hashes, which code, and `writes: []`).

To make the source citations tamper-evident, write a read plan first (which
sources, which checks — see
[verification acquisition](../verification-acquisition.md)), run
`python3 scripts/triage.py verify --plan verification-plan.json --out
verification`, read what came back, and add `--verification verification` to
`run`. This step makes network reads and hashes them; it runs no code and
proves nothing about correctness — a human still reads the sources.

As the final composer, run `/prose-editing` **exactly once over the whole
batch of drafts, in the form they will be published**. A run that stops at
previews passes the drafts `run` wrote. A run that continues through
`finish` passes the re-rendered drafts, because `finish` folds the
follow-through results — `finding`, `verification`, `next`, `resolution` —
into the posted text: run the pass after the last `finish` rerun and before
delivery posts anything. If it finds a defect, fix the assessment or the
results row and rerun; never hand-edit a draft into something the checks
did not verify. An unavailable `/prose-editing` is
recorded as a gap, not silently skipped.

Read `START-HERE.md` for the current queue, then
`01-triage/comments/KEY.md` for the exact draft and
`01-triage/audit/bugs/KEY.md` for the proof, validation, fix plan, owner,
next step, and the comment's delivery status. `review_required` and
`suppress` are statuses, not missing findings; they hold that bug's
delivery. The root review index contains the handoff for each issue.

## 6. Finish and deliver

Investigate each remaining uncertainty, exercise the available reproduction and prepare each supported local change — for bugs on the `RHDH Documentation` team, the supported local change is a suggested-fix Markdown or text file for the ticket, not a patch against a repository. Record attempted checks and external blockers. Follow [the fix event and finish workflow](review-events.md) to validate every selected outcome and rebuild the queue. Report the root `START-HERE.md`, the tested proposals, the delivery holds and the next decision per bug.

Then run the delivery stage — the default final stage of a normal run, skipped in dry-run or read-only mode: apply the planned labels with approval, attach any docs-team suggested-fix file, post the ADF comment **as a private comment** (`visibility: {"type": "group", "value": "Red Hat Employee"}`), open the primary and backport pull requests, and record the Review handoff, reading the issue back after each write as [review events](review-events.md) describes. Each external write is stated with its target and approved first; a withheld approval holds that step and the rest of the run continues. In dry-run or read-only mode, stop at the previews and leave publication to the reviewer. Private by default is a safety net — see `RHDHBUGS-4214` and `CHAI-1123`.

## Propose missing Team and Components

The `fetch` export already carries the full field set. For each selected
bug, check Team and Components. Read the parsed `team` value the export,
manifest and brief already carry — never hand-parse the raw field, whose
shape varies by field type: on this tenant `customfield_10001` is the
Atlassian Teams field, an object like `{id, name, title, avatarUrl, …}` with
no `value` key, so a select-style read reports a set Team as unset. When
either parsed value is empty,
build the routing proposal with `/rhdh-jira-update`'s routing workflow — its
read steps only: fetch the live RHDH teams and the project's component list
from Jira, and match the owning team against the team ownership reference.
Record the proposal in the finish row as `proposedRouting` with `team` and/or
`components`, and `finish` renders it beside the other proposed Jira fields
as "Proposed Team: …; components: …." for every stage. Delivery applies it
through `/rhdh-jira-update`, which fills only the fields that are still
missing; a dry-run or read-only run leaves it as a recorded proposal.

## Harvest the run metrics

Run this the same day the run finishes: the harness store prunes per-call
detail after roughly a week, and a late harvest silently loses it.

```bash
python3 scripts/triage.py metrics --run review
```

The harvest is read-only and never blocks triage: a bug that cannot be
harvested is recorded as an error in the rollup and the rest still write. It
writes one receipt per bug under `01-triage/audit/metrics/<KEY>.json`, a
sanitized copy named `<KEY>-triage-metrics.json` for Jira
attachment — the name is stable per bug, so a re-harvest overwrites the
local copy rather than adding another file, and delivery skips a bug
whose receipt is already attached — and the batch rollup
`01-triage/audit/metrics.json`. Timings,
turns, tokens and every tool call come from the harness store; verdict,
verification and the estimate block come from `packets.json`. The receipt
schema is documented in [report schema](../report-schema.md).

Two ledger lines make the receipts trustworthy, and both are one append
each — the only cost the harvest adds to a live run:

- when the orchestrator spawns an investigator, append
  `{"event": "bug.start", "key": "RHDHBUGS-3050", "session": "ses_…"}`
  to `01-triage/audit/metrics/ledger.jsonl`, so the receipt resolves its
  sessions by record instead of by session-title convention;
- when a composed skill (for example `/rhdh-context`) returns, append
  `{"event": "skill.end", "skill": "rhdh-context", "session": "ses_…"}`,
  which upgrades that skill's attribution from a bounded segment to a
  measured one.

Without a ledger the harvest falls back to matching session titles
(`Investigate <KEY>`, `Retry <KEY>`) and marks the receipt
`recordSource: "heuristic-title-match"`.

The `Triage metrics:` footer pointer and the Jira attachment are on by
default (`ATTACH_METRICS_RECEIPT` in `scripts/bugtriage/comments.py`); the
footer renders the pointer only when a verified upload is recorded in
`01-triage/audit/delivery.json`, so a draft never references a file the
ticket does not carry. At delivery time, attach each bug's sanitized
receipt, then re-run `finish` with the same results before posting the ADF
comment, so the footer names the receipt a Jira reader can open. `finish`
prints which keys still lack a verified attachment; those footers omit the
`Triage metrics:` line until the upload is recorded:

```bash
JIRA_SITE=stage-redhat.atlassian.net JIRA_EMAIL=you@example.com \
JIRA_API_TOKEN=… python3 scripts/triage.py metrics --run review --attach
```

The upload uses `POST /rest/api/3/issue/KEY/attachments` (acli has no
attachment upload command), reads the issue back to confirm the filename,
and records every verified write in `01-triage/audit/delivery.json`.
When the issue already carries a receipt — the stable name or a legacy
dated name — no second file is attached; the existing one is read back and
compared against this run's harvested receipt, and a stale file from an
earlier triage stays unverified, so the footer omits the pointer. Delete
the stale attachment and re-run to replace it.
Credentials come from the environment or `--site/--email/--token-file`;
the harvest itself never reads secrets. If the comment was already posted
without the pointer, update that comment in place rather than posting
again, re-sending the same `visibility` object so the update cannot clear
the private restriction, and read the comment back to confirm the
restriction — the repeat-suppression marker matches both footer forms.

## Scoring against known answers

```bash
python3 scripts/triage.py evaluate --packets review/01-triage/audit/packets.json \
  --truth labels.json --strict
```

Use bugs whose answers were established independently (see
[verification](../verification.md)). Report wrong "still valid"
calls as readily as wrong close recommendations. A good score on one run
certifies nothing about accuracy in general, and never certifies unattended
delivery or closure.
