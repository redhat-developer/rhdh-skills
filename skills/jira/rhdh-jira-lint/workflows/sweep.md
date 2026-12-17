# Sweep

One pass over a scope: discover dates, find violations, investigate, apply the
procedure, verify, comment, and report. Nothing here assumes a file or wrapper
was prepared beforehand.

## 1. Scope

Ask only when it is not inferable. A sweep is bounded by one of:

- a person (`--assignee me`), the weekly personal pass;
- a team (`--team "RHDH Install"`);
- a release (`--release 1.10.0`), the freeze pass;
- an explicit JQL or key list.

Load [../references/rules.md](../references/rules.md) and
[../references/investigation.md](../references/investigation.md) before acting.
The exemption list decides what not to touch; the investigation rules decide what
may be written.

## 2. Dates

Invoke `/rhdh-release-schedule` for the active releases and for any planned
version in scope. It owns the RHDHPLAN release Feature and the schedule
spreadsheet; do not read either source directly.

Transcribe what it returns into a temporary JSON file:

```json
{
  "releases": [
    {
      "version": "1.10.0",
      "feature_freeze": "2026-04-28",
      "code_freeze": "2026-05-19",
      "ga_announce": "2026-06-10"
    }
  ]
}
```

`ga_announce` is the field that becomes `ga_push`. Never use Go/No Go, Docs
Freeze, or an inferred date. A version the skill reports as TBD is omitted from
the file; the scanner will list it under `calendar_missing_versions`.

There is no persistent calendar cache. Nothing is read from the environment or
the working directory: the file is passed with `--release-calendar` or the
date-dependent rules are reported as not run.

## 3. Scan

Two routes. The **snapshot route needs no Jira credentials** — use it whenever
the host already has an authenticated Jira integration (an agent session, a
runner like chai-bot). The live route is for environments with the token file;
see [../references/snapshot.md](../references/snapshot.md) for the contract.

**Snapshot route (preferred for previews):**

```bash
# 1. Print the fetch spec for the host's authorized integration
uv run scripts/scan.py --emit-query --assignee me

# 2. Host runs the JQL and the field-metadata fetch, writes snapshot.json
# 3. Scan offline — no credentials are read
uv run scripts/scan.py --snapshot snapshot.json \
  --release-calendar /tmp/release-dates.json > /tmp/lint-scan.json
```

If the scan warns about parents missing from the snapshot, fetch those keys,
append them to `snapshot.issues`, and scan again — inheritance degrades to
`choose` without them.

**Live route (token file present):**

```bash
uv run scripts/scan.py --assignee me --release-calendar /tmp/release-dates.json \
  > /tmp/lint-scan.json
```

Keep the JSON report either way: the executor requires it as `--scan-report`
and verifies the plan against it. Read three things before acting:

- `scope.truncated` — a truncated sweep has not seen the backlog; its count is
  not a backlog count.
- `scope.calendar_missing_versions` and `scope.calendar_problems` — a date rule
  did not run for those versions. Say so; do not report absence as compliance.
- `waived` — active human exemptions. They are not findings.

`scope.batch` names the issues this run may plan — five by default, selected in
the documented priority order (freeze and GA violations first, then
parent-inheritance findings, then the rest; oldest first within a tier, ties by
key). The plan covers exactly that batch; the executor refuses issues outside
it. The next run's scan selects the next batch.

`mention` on each finding names the owner for the run summary; the comment
itself addresses nobody.

## 4. Investigate

For each finding, follow [../references/investigation.md](../references/investigation.md)
and gather the evidence its rule requires. A missing field is a judgment the
sweep makes and records — the system does the work.

Stop at the first of these that applies:

- the rule supports a fill → plan the write with its basis;
- a person deliberately exempted it → leave it, no comment;
- the decision is a release commitment → escalate with the options.

## 5. Plan

Walk the findings in this order: `review-waiver`, `derive`, `escalate`,
`estimate`, `classify`, `draft`. Parents before children.

Every finding becomes exactly one schema 2 entry:

- `supported` — the evidence is sufficient; carry `set` and an empty-only
  precondition;
- `insufficient` — do not write; carry one specific question;
- `human_required` — do not write; carry the decision and options;
- `waived` — do not write; record the existing exemption.

One uncertain field does not block other supported fields on the same issue.

```json
{
  "schema": 2,
  "run_id": "20261120T1015Z-rhidp-backlog",
  "scan_digest": "b17c9f0ad929e440db6e0d9c7bc1a3d9c4dbcbf3b3ea5cd4b8dd6e4e59a01b70",
  "scope": {"jql": "project in (RHIDP) AND updated >= -365d"},
  "fields": {
    "story_points": "customfield_10028",
    "size": "customfield_10029",
    "rn_type": "customfield_10030",
    "rn_text": "customfield_10031",
    "rn_status": "customfield_10032"
  },
  "issues": [
    {
      "key": "RHIDP-1234",
      "summary": "Improve authentication timeout handling",
      "project": "RHIDP",
      "issuetype": "Story",
      "status": "In Progress",
      "labels": [],
      "expected_updated": "2026-11-19T14:22:03.000-0500",
      "mention": {
        "accountId": "5b10a...",
        "displayName": "Jane Doe",
        "role": "assignee"
      },
      "findings": [
        {
          "rule": "LINT-COMPONENT",
          "action": "derive",
          "decision": "supported",
          "reason": "Component inherited from RHIDP-900.",
          "evidence": {
            "basis": "Parent RHIDP-900 has one component: Authentication.",
            "parent": "RHIDP-900",
            "parent_components": ["Authentication"]
          },
          "set": {"fields": {"components": [{"name": "Authentication"}]}},
          "precondition": {"field": "components", "state": "empty"}
        },
        {
          "rule": "LINT-POINTS",
          "action": "estimate",
          "decision": "insufficient",
          "reason": "Scope is ambiguous between the provider change and migration.",
          "evidence": {
            "basis": "The description and child spike disagree about migration scope.",
            "question": "Is the scope the provider change alone, or does it include migration?"
          }
        }
      ]
    }
  ]
}
```

Use the API field name for standard fields (`components`, `priority`,
`fixVersions`) and the resolved ID from the scan's `fields` map for custom ones.
The precondition is always the same field the finding writes. A remediation
write uses `state: "empty"` — the field must still be blank, where blank means
what the scanner means: an empty ADF document and a priority of `Undefined`
count as blank. The one exception is `LINT-FIXVERSION-MULTI`, which fires on a
populated field: its write uses `state: "equals"` with the scanner-recorded
`current_versions`, so it only removes the duplicate when nothing newer has
landed. `state: "equals"` is otherwise reserved for revert plans, which
`scripts/apply.py` generates with `"revert": true`.

Write the plan to the temporary directory, not into a checkout.

## 6. Dry run and gate

```bash
# Snapshot route — no credentials; preconditions checked against the snapshot
uv run scripts/apply.py --plan /tmp/lint-plan.json \
  --scan-report /tmp/lint-scan.json --snapshot snapshot.json \
  --out /tmp/lint-review

# Live route — token file present
uv run scripts/apply.py --plan /tmp/lint-plan.json \
  --scan-report /tmp/lint-scan.json --out /tmp/lint-review
```

Dry-run is the default mode; no flag writes to Jira. The executor validates the
plan against the scan report it was built from (digest, finding correspondence,
proposals, batch membership), re-resolves the field mapping (live, or from the
snapshot's field metadata), and checks every precondition — then reports
`planned` instead of writing. `--snapshot` implies dry-run and cannot be
combined with `--confirm`: a confirmed run must recheck and write against live
Jira. `--out` writes the readable review tree (`01-lint/START-HERE.md` decision
page plus `comments/<KEY>.md` — the exact comment body as Jira will render it,
one file per issue) — the same layout `rhdh-bug-triage` uses.

A `skipped` outcome means the issue or a field stopped matching the plan. Drop
that issue from the next attempt. A blocked or escalated finding is not a write
and remains in the report.

Interactive: invoke `/mutation-gate` and state the set as a table — one row per
issue with the field, before, after, basis, and the derived comment body. An
unattended run is authorized only by the schema 2 plan and the executor's
mechanical checks.

## 7. Apply

```bash
uv run scripts/apply.py \
  --plan /tmp/lint-plan.json \
  --scan-report /tmp/lint-scan.json \
  --confirm \
  --receipt /tmp/lint-receipt.json \
  --revert-plan /tmp/lint-revert.json
```

`apply.py` groups writes by issue, verifies scope and preconditions, writes the
issue once, reads every field back, and only then posts one comment. If any
write on an issue fails, that issue gets no comment. Comments are restricted to
the `Red Hat Employee` Jira group.

A confirmed run takes an exclusive lock next to the receipt, so two automated
runs cannot overlap; a retry with the same run ID re-takes it. The receipt
embeds the validated plan and is written before the first mutation, so an
interrupted run leaves the intent and every result already applied. The run
lock is single-host: a killed run leaves the lock and the next run with a
different ID refuses until it is removed.

The executor stops a rule or field class after a `400`, `403`, repeated `429`,
or read-back mismatch. A `400` on a grouped update stops every rule in that
payload — the failing field cannot be identified — and those rules stay
stopped for the rest of the run. It stops the whole run on `401` or a
permission failure while reading an issue. If any supported rule on an issue is
stopped, the whole issue is skipped so the run never leaves a partial field
batch. Other issues and unaffected rules continue.

## 8. Human decisions

An escalated finding (freeze and GA violations, expired waivers) is never
written as a field change. It gets one terse line in that issue's receipt
comment — `Needs a decision: <options>.` — and is grouped by owner in the run
summary:

```text
Needs your call (2)

RHIDP-1250 — 1.10.0 Feature Freeze (2026-04-28), priority Major
  1. move to 1.11.0          acli ... --fixVersion 1.11.0
  2. escalate to Critical    needs PM + Release Manager exception
  3. descope                 close with the matching resolution
```

If there is no owner — unassigned and no reporter — the escalation goes to the
team lead named in the scope, not into the void.

## 9. Receipt

Report the counts by outcome, every completed operation with before and after,
every comment outcome (`created`, `unchanged`, `planned`), and any human
decisions. The receipt is required for confirmed writes and contains the
run ID, plan hash, scan digest, Jira host, evidence, before and after values,
comment ID, and comment visibility. Keep it: the next sweep and any guarded
rollback depend on it.

A sweep is not finished when the report is printed. It is finished when every
finding in the batch has an outcome, every planned issue carries exactly one
terse receipt comment, and the durable receipt and guarded revert plan have
been written. The batch is small by design — finishing the batch is finishing
the run; the next batch is the next run.
