# Unattended remediation for one skill

**Status:** Accepted.

## Context

The RHDH Jira lint job finds hygiene violations and sends them to assignees in
Slack. The findings are frequently seen and not acted on, so the job's output is
not the outcome the team wants: a compliant issue.

An agent can now do the work instead — investigate the issue, size it from its own
scope, set the field, and record why. But [ADR-0007](0007-write-gate.md) requires
every external write to be stated and approved, and [ADR-0001](0001-agent-assisted-workflows-over-ci-automation.md)
chose agent-assisted workflows over always-on bots. Neither anticipated an agent
doing routine, bounded field updates on a schedule.

Three options were considered for authorizing an unattended run:

- **A runner-side policy file** listing pre-approved operation classes. Rejected:
  it duplicates the skill's rules in a second artifact that drifts, and the
  safety decision moves to whoever edits the runner configuration.
- **A blanket exemption for Jira writes.** Rejected: unbounded, and it would
  authorize transitions and closures nobody asked for.
- **The skill's published procedures are the authorization.** The invocation
  authorizes exactly the rule set and remediation procedures that ship in the
  skill, and the executor enforces them mechanically.

## Decision

For `/rhdh-jira-lint` only, an unattended invocation authorizes the operation
classes and limits published in that skill. There is no separate policy file.

The authorization is bounded by what the executor checks immediately before each
write:

- the finding is represented in a schema 2 plan with rule-specific evidence;
- the field still holds the expected empty value;
- the issue is still in the resolved project, status, issue type, and expected
  `updated` timestamp;
- the payload uses a field and value the rule supports;
- the plan does not exceed fifty issues or fifty operations;
- every write is read back, and a mismatch is reported as failed;
- at most one consolidated comment is posted per issue per run: a write receipt
  only after every write on that issue verifies, and an unresolved-only comment
  that carries the blocked question or the escalated options and never repeats
  while the finding is unchanged;
- comments are restricted to the `Red Hat Employee` Jira group;
- field writes and comments suppress Jira notifications;
- the receipt and guarded revert plan are written durably after every issue.

The skill never writes transitions, closures, assignments, or exemptions, and
never derives `Blocker` or `Critical`. Those remain behind `/mutation-gate` and a
person, in every mode.

## The rule set the authorization covers

An unattended invocation authorizes remediation of exactly these rules, and
nothing else:

| Rule | What it flags | Skipped when | What the skill does about it |
|---|---|---|---|
| `LINT-COMPONENT` | Ticket has no Component/s | never | Copies the component set from the parent; otherwise a human picks |
| `LINT-PRIORITY` | Priority is empty or literally "Undefined" | never | Inherits the parent's priority; classifies Normal/Major/Minor from stated impact; never sets Blocker/Critical itself |
| `LINT-SIZE` | Epic or Feature has no T-shirt size (XS–XL) | team is `RHIDP - Documentation` | Estimates from the issue's own scope; blocks (asks a question) when the scope is too vague |
| `LINT-POINTS` | Story, Task, or Bug has no Story Points (1, 2, 3, 5, or 8) | team is `RHIDP - Documentation` | Estimates from acceptance criteria and scope; blocks rather than guess |
| `LINT-FIXVERSION-MULTI` | Ticket carries more than one Fix Version | never | Keeps the single active-release version (or the parent's); otherwise a human picks which release owns it |
| `LINT-FF-PRIORITY` | After **Feature Freeze**, an open ticket's priority is below Critical | component is `Release` | Never writes — escalates with three prepared options: move to a later release, raise priority (needs PM + Release Manager), or descope |
| `LINT-CF-PRIORITY` | After **Code Freeze**, an open ticket's priority is below Blocker | component is `Release` | Same escalation |
| `LINT-GA-OPEN` | A ticket is still open after its release has **shipped (GA)** | nothing, not even `Release` | Escalates: close it with the matching resolution, or move it to a follow-up release |
| `LINT-RN-TYPE` | Feature or Bug after Feature Freeze has no Release Note Type | component is `Release` | Classifies it (e.g. Bug Fix) from the change itself; asks the product owner when two types both fit |
| `LINT-RN-TEXT` | Release Note Text is empty while the type isn't "Release Note Not Required" | component is `Release` | Drafts the note from the summary and outcome; an empty document counts as empty |
| `LINT-RN-STATUS` | Release Note Status is empty while the type is set | component is `Release` | Sets it to `Proposed` — this one is mechanical |

**Exclusions that apply to every rule** — these tickets are never flagged at all:

- Status `Closed` or `Release Pending`
- Subtasks
- Issue type `Outcome`
- Summaries containing `[test execution]`
- Tickets outside `RHIDP`, `RHDHPLAN`, `RHDHBUGS`
- Tickets not updated in the last 365 days (the scan window)
- Tickets carrying an active waiver label:
  - `hygiene-waived` — permanent, never expires
  - `hygiene-waived-YYYY-MM` — expires at the end of that month, then comes back as a `review-waiver` finding asking a human to renew, fix, or retire it

Two things worth knowing about how they behave: the freeze and release-note rules only run when the skill can resolve a version's dates — a version with TBD dates is reported as "rules skipped" rather than silently passed. And the six writeable rules (component, priority, points, size, fix version, the three release-note fields) are the only ones the executor will ever write; the three freeze/GA rules are strictly human decisions.

Interactive invocations keep the existing gate. Other skills are unchanged: they
still state their operations and get approval.

## Consequences

- Changing the skill's procedure set changes what an unattended run may do, so
  procedure changes are reviewed as authorization changes, not as prose edits.
- The first scheduled runs are report-only, then dry-run, then writes, so the
  team sees the values before the bot can land them.
- A comment is still irreversible once posted. The batch hash prevents duplicates
  but not the first notification; the operation cap is the notification cap.
- Rollback is receipt-driven: the before values are recorded, and a revert is a
  new plan through the same gate.
- This does not authorize unattended writes for any other skill. A second skill
  that wants the same treatment needs its own decision.
