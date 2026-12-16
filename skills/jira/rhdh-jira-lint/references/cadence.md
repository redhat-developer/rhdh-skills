# Running without a person in the loop

The skill is built to be scheduled. The runner authenticates, invokes it, and
reports; it does not need a policy file, a wrapper workflow, or a calendar-refresh
job. Everything the unattended run needs is published here.

## What authorizes a write

An interactive invocation behaves like any other skill: state the plan through
`/mutation-gate` and get approval.

An unattended invocation is authorized by **invoking the skill** for its published
scope. That scope is this skill's procedure set — the rules in
[rules.md](rules.md) and the actions in [remediation.md](remediation.md) — and
nothing else. There is no separate automation policy to drift out of sync with
the skill, and no class of write that exists only in a runner configuration.

The executor enforces the limits; the prose is not the control:

- **dry-run is the default**: without `--confirm` nothing is written to Jira;
- every supported finding carries rule-specific evidence and an empty-only
  precondition (the one populated-field exception is the fix-version dedup,
  whose `equals` precondition is bound to the scanner-recorded versions),
  checked immediately before the write;
- the plan is verified against the scan report it was built from: the report
  digest is recomputed, every planned finding must exist in the report, an
  actively waived finding is refused, derive-class values must match the
  scanner's proposal, and each issue's expected `updated` must match the scan;
- the custom-field mapping is re-resolved against live Jira by name and must
  match the plan — a wrong or hallucinated field id cannot pass;
- the issue must still be in the resolved project, status, issue type, and
  expected `updated` timestamp;
- the payload must use a field and value the rule supports;
- plans above 50 issues or 50 operations are refused outright;
- a confirmed run takes an exclusive lock next to the receipt, so two automated
  runs against the same receipt cannot overlap; the full intent (the validated
  plan) is persisted before the first write, so an interrupted run is
  recoverable from the receipt;
- writes are grouped by issue and every field is read back;
- a comment is posted only when every field on that issue verifies;
- comments are restricted to the `Red Hat Employee` Jira group.

If a run needs a write outside that set, it stops and escalates. It does not widen
its own authority. Authentication, evidence, or validation failures exit non-zero
before any write: the executor fails closed.

## Previews need no credentials

The snapshot route ([snapshot.md](snapshot.md)) lets any host with an
authenticated Jira integration run the scan and the dry-run preview without
provisioning anything: the host fetches the query and the field metadata
through its own integration, writes them as a snapshot, and the scripts work
offline from the file. A scheduled runner previews this way; the
`Red Hat Employee`-restricted comments and field writes only exist on the
`--confirm` path, which requires the executor's token file. `--snapshot`
cannot be combined with `--confirm`.

## The loop

1. **Dates.** Discover milestones through `/rhdh-release-schedule` and pass the
   result to the scanner. A version with no usable date is reported; its
   date-dependent rules are skipped and unrelated rules continue.
2. **Scan.** `scripts/scan.py` applies the rule set and reports findings,
   exemptions, and calendar gaps.
3. **Investigate.** Each finding is resolved from the issue and its context, per
   [investigation.md](investigation.md).
4. **Plan.** Build a schema 2 plan with one decision per finding.
5. **Apply.** `scripts/apply.py --confirm` performs the bounded writes and
   derives comments only from fully successful issues.
6. **Summarize.** Return what was fixed, what is blocked, and what needs a person.

Steps 1 and 2 are read-only. A failure there stops before any write.

## Guardrails

**Empty-only.** A value that appeared since the scan is someone else's decision.
The operation is skipped, not forced.

**Estimate only before work starts.** A Story Point written onto an in-progress
story changes the sprint's velocity after the fact. Restrict estimation to issues
that have not started; escalate the rest.

**Derive before estimate.** Fix the parent's component and priority first, so a
child inherits the corrected value in the same pass.

**Stop on a shape failure.** A 400 on a grouped update stops every rule in that
payload — the failing field cannot be identified — and those rules stay
stopped for the rest of the run: the payload shape is wrong for every issue of
that class. A 403 is a permission, not a retry. A 429 backs off once and then
stops the class. A read-back mismatch also stops that class. A 401 or
read-permission failure stops the run; never repair credentials inside the
sweep. If a stopped rule affects one field on an issue, the whole issue is
skipped to avoid a partial batch.

**Bounded reads.** One issue, its parent, its children, its links, its recent
comments. A sweep that starts crawling the project for comparables has stopped
being deterministic.

## Idempotency

A second run with no new work must change nothing.

- Preconditions make a repeat write a skip.
- A write-batch comment carries a batch hash derived from the run ID and the
  canonical operations; a retry finds it and posts nothing.
- An unresolved-only comment is content-addressed instead: its hash comes from
  the findings and their explanation, not the run, so a scheduled run that
  finds the same unresolved violation posts nothing new. A materially changed
  finding — a new rule, a new decision, or a different explanation — gets a
  new comment.
- An existing human exemption is honored, not re-litigated.
- The receipt records before and after, so a value that flipped back is visible.

## Comments and notification budget

The comment is the audit trail: it turns a silent field edit into a record the
assignee can check. It is also the only place a run generates notifications.

- At most one consolidated comment per issue per run — never one per field —
  covering both the changes that landed and the findings left unresolved.
- No comment when nothing changed and nothing is unresolved, and none for an
  issue whose exemption stands.
- Blocked findings state the one question needed to unblock them; escalated
  findings present the prepared options. Neither is ever accompanied by an
  unauthorised change.
- Mention the assignee, else the reporter; if neither exists, post without a
  mention and escalate the unowned issue.
- Unresolved-only comments are content-addressed, so a scheduled sweep does
  not repeat the same question every week.
- The hard fifty-issue and fifty-operation caps are also the comment budget.

Jira notifies watchers per comment, so a cap is a notification cap. At the default
fifty, a run touches at most fifty issues.

## Reverting

Field changes are auditable in Jira history but not one-click undoable. The
receipt carries the before values and the executor can write a guarded revert
plan. A revert only restores a field when it still equals the value written by
the original batch, so it cannot overwrite a newer human edit — including a
full fix-version set, so a dedup is reversible.

A posted comment can be edited but not removed by the bot, and everyone mentioned
has already been notified. That is why the batch hash exists and why the body is
part of the approved set in interactive runs.

## Concurrency and recovery

The run lock next to the receipt is single-host and advisory. It stops one
runner from overlapping itself; it cannot coordinate two runners on different
machines, and a hard-killed run leaves its lock behind. The recovery is the
documented one: retry with the same run ID to re-take the lock, or remove the
file once the dead run is confirmed.

If the fields land and verify but the comment POST fails, the receipt records
the completed writes and the failed comment. That issue will not be re-planned
(the fields are now set), so post the intended comment body from the receipt
through `/rhdh-jira-update` as the manual fallback.

## First run

Run `scan.py` alone first. Read the findings, the warnings, and the calendar gaps.
Then run `apply.py` on the plan — dry-run is the default — and read the
preconditions and comment bodies. Only then pass `--confirm`. On a scheduled
runner, the first week should be report-only: the receipt tells you what the
skill would have done and whether the values were right, before anything is
written.
