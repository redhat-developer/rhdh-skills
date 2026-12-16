# Batch rules

The operating rules that govern a whole batch rather than a single bug.
The workflow applies them; this page is the reference.

## Priority order

Eligibility is opt-in: only bugs carrying the `rhdh-auto-triage-candidate`
label are picked, and operator-named controls bypass that gate. Review the
eligible bugs in the priority order: bugs carrying the `RHDH-Customer` label
first, oldest first; then non-customer bugs with a Blocker, Critical or Major
priority, newest first; then everything else, oldest first. Break ties by
Jira key. There is no minimum age. Include bugs across all affected
versions, priorities, assignees and teams. Skip bugs carrying
`rhdh-bug-triaged`. A bug without the candidate label surfaces as a screened
exclusion with that reason when a hand-supplied export contains one; the
live JQL filters them out server-side. Finish the current five before
refreshing the eligible Jira list. A completed investigation, including a
blocked one with an evidenced handoff, proposes adding the `rhdh-bug-triaged`
label — never the candidate label, which is a person's opt-in decision and
stays on the bug. Preserve other labels,
including `rhdh-bug-needs-cluster`. In the default end-to-end run the
planned labels are applied and verified at the delivery stage, before the
comment is posted; in dry-run or read-only mode both label operations stay
local previews. For posting after labels have been applied, follow the
`appliedLabels` instructions in
review events to render the verified label
state in the comment.

## Asking for a reproduction

When asking someone to reproduce an issue, supply `reproductionSteps` in the
finish result. Use ordered instructions: name the reported version and
setup, the trigger, the expected result and the reported symptom. Then ask
for the same test on the exact current release verified for the run, under
equivalent starting conditions. State what to record for each version. If
the original version or steps are missing, ask the reporter for them
instead of guessing.

Read the report and discussion before asking for more detail. If
reproduction is still unclear because the report lacks information, record
what was observed and set `reporterReproRequest` in the finish result. Ask
the reporter for the specific missing steps, expected or actual result,
version, or sanitized evidence needed to proceed. Distinguish local test
conditions from the reporter's environment.

## Cluster verification

Never provision a cluster for triage. Trace the reported path in the
released code, configuration and tests first. Link a verified shipped fix
in the Jira draft. If the evidence identifies an outstanding defect,
prepare and test a local PR proposal and link it in the draft. When the
code and available evidence cannot distinguish the cause and an existing
cluster is needed, keep the bug open. Set `clusterVerification` in the
blocked finish result to a question the named verifier can answer from
their existing environment. Spell out the reported steps and the observable
result for each. Delivery adds `rhdh-bug-needs-cluster` and asks the
verifier to record the result and remove the label; a read-only run
previews it instead.

## Customer names and identifiers

RHDHBUGS tickets must omit customer names. When the issue text names a
customer, continue ordinary technical triage and set
`customerNamePresent: true` in the finish result. The local Jira draft tags
the reporter to anonymize the issue. Write all draft prose without the
name. A label or support link alone does not establish that a name appears
in the text.

Investigate and draft the normal technical outcome for every selected
RHDHBUGS bug. Keep customer identifiers out of PR drafts. A support link
does not introduce a coordination step or change the assignee, comment or
closure criteria.
