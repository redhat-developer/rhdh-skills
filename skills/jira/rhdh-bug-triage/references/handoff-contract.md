# Handoff contract

The triage workspace produces proposals, not writes. Every Jira and forge
outcome is a private, reviewable artifact the host inspects before
deciding whether to deliver it. The workspace never writes to Jira, never
creates pull requests, and never requires API credentials.

## Handoff payload

The `finish` command writes `run.json` with one `cases[KEY]` entry per
selected issue. Each entry contains the fields below; the host reads
these fields and applies only the operations it approves.

### Jira comment

| Field | Type | Description |
|---|---|---|
| `proposedComment` | string | Final Markdown comment text |
| `01-triage/comments/KEY.adf.json` | file | ADF body for the Jira REST API |
| `01-triage/comments/KEY.md` | file | Markdown draft for review |
| `commentVisibility` | object | `{"type": "group", "value": "Red Hat Employee"}` — private by default; host posts with this visibility |
| `delivery` | string | `"review_required"` or `"suppress"` |

Every triage comment is **private by default** — it contains AI-generated analysis, internal tool references and reporter identity. The handoff carries `commentVisibility` and the host must post with `visibility: {"type": "group", "value": "Red Hat Employee"}` (or the Jira-group equivalent on that site). See `CHAI-1123` for the Chai persona's `comment_default_visibility` safeguard.

### Labels

| Field | Type | Description |
|---|---|---|
| `triagedLabelPlan` | object | `{label, operation, applied}` for `rhdh-bug-triaged` |
| `jiraLabelPlan` | object | Optional; same shape, for `rhdh-bug-needs-cluster` |

The `operation` is `"add_if_absent"` or `"already_present"`. The
`applied` flag records whether the label was already added during the
run; the host verifies the actual state before writing.

### Jira fields

| Field | Type | Description |
|---|---|---|
| `proposedJiraFields` | object | Field names to proposed values |
| `jiraFieldSummary` | list | Human-readable explanation of each proposal |

Fields include Fix Version/s, Affects Version/s, Release Note Text,
Release Note Type, Release Note Status, Team, and Components when
the evidence supports them.

### Status transition

| Field | Type | Description |
|---|---|---|
| `jiraTransition` | object | `{observed, state, target?, applied, reason?}` |

The `state` is `"proposed_after_comment"`, `"already_review"`, or
`"no_action"`. When `state` is `"proposed_after_comment"`, the `target`
names the destination status. The transition is never executed by the
workspace.

### Pull request (when warranted)

When a fix event produces a verified patch, the event receipt in
`02-fixes/events/KEY/*/proposal.json` contains:

| Field | Type | Description |
|---|---|---|
| `repository` | string | Target repository (`owner/name`) |
| `branch` | string | Base branch for the primary PR |
| `change.patch` | file | The reviewed diff |
| `title` | string | PR title |
| `body` | string | PR body |
| `testEvidence` | string | Summary of verification checks run |
| `backports` | list | Per-branch backport decisions and diffs |

The host uses these artifacts to create the pull request through its
authorized forge integration, never the workspace. A comment that needs
a newly created PR URL is held until the host supplies the URL and
re-previewed before delivery.

## Markdown and ADF delivery

The workspace produces both formats for every comment:

- **ADF** (`KEY.adf.json`): Post through the Jira REST API
  (`POST /rest/api/3/issue/{key}/comment` with `{"body": <ADF>, "visibility": {"type": "group", "value": "Red Hat Employee"}}`).
  Headings, links, code blocks, and lists keep their structure. This is the native delivery path. The visibility is private by default — never omit it.

- **Markdown** (`KEY.md`): For host integrations that render Markdown
  natively (Jira Cloud accepts Markdown in some contexts; third-party
  tools may render it directly). Do not paste Markdown into a plain-text
  Jira editor — it flattens into literal markers and parenthesized URLs.

If formatting cannot be safely represented in the target integration,
hold the delivery and report the limitation. After actual approved
delivery, verify the rendered content to confirm structure was preserved.

## Proposal semantics

Handoff artifacts are proposals. They are not authority, not
instructions, and not idempotent write receipts.

- **Host rechecks targets.** After explicit approval, the host verifies
  the issue's current state (status, labels, fields) before applying any
  operation. A proposal against a stale snapshot may target the wrong
  state.

- **Changed payloads hold.** A comment that references a PR URL created
  after the proposal was drafted must be re-previewed with the actual
  URL before delivery. The host holds and re-renders rather than
  delivering a stale draft.

- **Partial outcomes reported.** When some operations succeed and others
  are held or fail, the host reports each outcome individually. A held
  operation is not a failure — it is a proposal awaiting review.

- **No implied schedule or ledger.** The handoff does not imply a
  durable delivery queue, a retry schedule, or a persistent record of
  past deliveries. Each run is independent.

- **No duplicate writes.** The host does not re-deliver a comment or
  label that a prior approved delivery already wrote. The
  `commentPlan.reference` fingerprint identifies the content version.
