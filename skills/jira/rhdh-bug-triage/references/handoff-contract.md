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
| `commentVisibility` | object | `{"type": "group", "value": "Red Hat Employee"}` — private by default; host posts and updates with this visibility |
| `delivery` | string | `"review_required"`, `"suppress"`, `"comment_only"` or `"review_only"` |

Every triage comment is **private by default** — it contains AI-generated analysis, internal tool references and reporter identity. The handoff carries `commentVisibility` and the host must post with `visibility: {"type": "group", "value": "Red Hat Employee"}`. Every update to an already-posted comment re-sends the same `visibility` object — an update payload without it can clear the restriction. See `CHAI-1123` for the Chai persona's `comment_default_visibility` safeguard.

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
  Headings, links, code blocks, and lists keep their structure. This is the native delivery path. The visibility is private by default — never omit it, on create or on update: an update payload without `visibility` can clear the restriction.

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

## Comment-only handoff

For a blocked, unclear finding with outstanding gaps, verification errors or
an undetermined investigation outcome, read the finished case in `run.json`.
A blocked case with a directly evidenced fix PR selected for review also uses
this route for `still_valid`, `needs_repro` or `unclear`. Keep the verdict
supported by released behavior. Identify the available test results, link
the PR and tell the reviewer which check requires their environment.
When `delivery` is `comment_only`, preview the standard ADF comment. It
identifies the established finding, checks performed, remaining uncertainty,
next action and packet fingerprint. Only the comment and sanitized metrics
receipt are eligible for approval. Keep the issue's status, labels and fields
as observed. Resolve any comment-history review hold before posting.
A suppressed comment plan retains the private `review_only` preview.
Dry runs end at the preview.

1. Harvest metrics before the workspace closes. On Chai without compatible
   session timing, run `triage.py metrics --run RUN --packets-only`.
   Inspect `01-triage/audit/metrics/KEY-triage-metrics.json`. Its verdict,
   estimate and verification come from this run's packet; any elapsed time,
   tokens, turns, tool calls, skills, coverage or model the harness measured
   (via an optional `01-triage/audit/metrics/<KEY>.chai.json` sidecar) are
   preserved, with unmeasured per-call breakdown otherwise null.
2. Show the comment, receipt and intended footer to the reviewer. Ask for
   approval for the specific issue and operations.
3. After approval, use the host's attachment integration or
   `triage.py metrics --run RUN --attach-only --key KEY` with Jira REST
   credentials. `--attach-only` reads an existing attachment back and
   compares it with this run's harvested receipt before recording it as
   verified; a stale file from an earlier triage under the same name
   stays unverified and the footer omits the pointer — delete it and
   re-run to replace it. An attachment that cannot be read back clears
   the earlier verified record the same way, so the footer omits the
   pointer until a later run verifies it. Record a host upload without credentials using
   `triage.py metrics --run RUN --record-attachment KEY=FILENAME` where
   FILENAME is the name the host reports Jira accepted — hosts may rename
   the file on upload, and the footer must name what a Jira reader can
   actually see. The host verifies the uploaded content matches the
   approved file before recording it. Never hand-edit the draft to swap
   the filename.
4. Rerun `finish` with the same results. The footer names the recorded
   attached filename once the upload is verified; before that it omits
   the `Triage metrics:` line entirely, and `finish` prints which keys
   still lack a verified attachment. Post the ADF from
   `01-triage/comments/KEY.adf.json` exactly as written, as the `body`
   value with `visibility` in the payload — converting the
   Markdown yourself instead of posting this ADF has broken comment
   rendering on Jira before. Check the issue for the fingerprint before
   posting and on readback.
   If verification fails, report the attachment failure and show the revised
   comment for approval. Keep detailed metrics in the local audit.
