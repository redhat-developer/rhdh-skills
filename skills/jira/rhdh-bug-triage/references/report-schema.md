# What an investigator fills in, and what comes out

## One file per bug

`template` creates `assessments/KEY.json`; the investigator fills it in. The
filename, the `key` and the picked bug must agree. Valid `verdict`:
`duplicate`, `already_fixed`, `still_valid`, `no_longer_valid`,
`needs_repro`, `unclear`. Unknown fields create no new powers.

Missing assessments, unfilled or unknown verdicts and malformed input stop
the run — they do not produce a quiet "unclear". An investigated `unclear`
is supported. Output directories must be empty, so stale drafts cannot
survive a rerun.

## Evidence

Each item needs all four parts:

```json
{
  "type": "code",
  "ref": "https://github.com/example/product/blob/VERIFIED_TAG/path/to/source.ts",
  "why": "One sentence: what this exact released file proves about the reported problem.",
  "strength": "direct"
}
```

Types: `jira`, `pr`, `commit`, `release_note`, `code`, `doc`, `repro`,
`comment`, `ci` (a CI or nightly job result, for example a prow build
page). Strengths: `direct`, `strong`, `supporting`, `limited`. `limited`
keeps a lead or an access limitation on record with zero proof weight — it
can never satisfy a rule that needs direct evidence. Invalid citations are
kept in `invalidEvidence` and block firm verdicts. Never upgrade something
you did not read to proof. Ignore the input confidence if one is present;
the tool computes its own score.

## The checks (`investigation`)

Required by `run --require-investigation`. Fill in `status` (`completed` or
`blocked`), the exact numeric `release`, a plain `scope` (what you actually
looked at), the causal `mechanism` (what goes wrong and why), and the
`requirements` — one per promise the bug makes. Each requirement has:

- `statement` — the promise, in your words;
- `observed` — what you saw;
- `result` — `satisfied`, `violated` or `unknown`;
- `method` — `code`, `runtime`, `documentation`, `dependency`, `artifact`
  or `report`;
- `refs` — links from your evidence list that prove it.

A passed or failed requirement needs direct evidence matching its method;
`report` is only for an unknown behavioural result, never proof. A finished
investigation has no unknown requirements. A blocked one needs exactly one
unknown and a `blocker` naming the missing check. These structural checks
prove the work was done, not that it was done right — a human still reads
the citations.

## Does it still happen? (`validation`)

```json
"validation": {
  "release": "VERIFIED_RELEASE",
  "method": "code",
  "result": "persists",
  "summary": "Why the reported steps still reach the broken code in this release.",
  "refs": ["https://github.com/example/product/blob/VERIFIED_TAG/path/to/source.ts"]
}
```

- `release`: the exact version you verified, matching `--current-release`.
  Never leave the placeholder in.
- `method`: `code`, `runtime`, `documentation` or `dependency`.
- `result`: `persists`, `resolved` or `unknown`.
- `refs`: cited evidence of the matching kind — code uses `code`/`pr`/
  `commit`; runtime uses `repro`; documentation uses `doc`/`release_note`;
  dependency inspection uses the relevant released record. All must be
  `direct`.

`still_valid` needs a cited `persists`. `no_longer_valid` needs a cited
`resolved` **plus** `proof.scopeRemoval`. Anything less downgrades to
`unclear`, and the draft says the limit. A result that contradicts the
verdict stays visible; it is never ignored to save a conclusion.

## Firm proof (`proof`)

Maps claim names to `{summary, refs}` — plain reasoning plus direct links
from the evidence list:

| Verdict | Claims |
|---|---|
| `duplicate` | `sameFailure`, `sameTrigger`, `sameFix`, `canonical` (the first two cite both tickets) |
| `already_fixed` | `fixMatches`, `releaseContains`, `validation` |
| `no_longer_valid` | `scopeRemoval` |

An already-fixed assessment also fills in `fix`:

```json
"fix": {
  "pr": "https://github.com/example/product/pull/123",
  "commit": "",
  "merged": true,
  "coversWholeIssue": true,
  "release": "VERIFIED_CARRYING_RELEASE",
  "released": true,
  "reviewRelease": "VERIFIED_RELEASE",
  "containedInReviewRelease": true
}
```

Supply `pr` or `commit` (both if you have both). The booleans must be JSON
`true` and assert facts you actually verified — the tool checks their shape,
not their truth. The carrying release must be the same age as or older than
the one under review.

`review: {"independentPasses": 2, "agree": true}` summarizes two real,
agreeing, independent reviews (duplicate and fixed verdicts only). Save
their reasoning and say in `notes` where they ran. Disagreement: `agree:
false`, and the verdict stays uncertain — never manufacture agreement.

An uncertain assessment may add `nextCheck`: a `method`, one bounded
`question` ending in `?` (up to 400 characters), and `refs`. It renders as
a question for a human, never a command or a close action.

## The fix plan (`fixPlan`) — every bug gets one

```json
"fixPlan": {
  "approach": "Accept the notebook file-type set in the chat upload validator and share the error copy.",
  "areas": [{"repository": "owner/repo", "paths": ["plugins/chat/src/utils/attachment-utils.ts"]}],
  "complexity": "small",
  "refs": ["https://github.com/example/product/blob/abc123/handler.ts"]
}
```

- `approach`: what a fix would change and why that resolves the reported
  problem. For `duplicate`, `already_fixed` and `no_longer_valid`, describe
  the resolution action instead.
- `areas`: where the fix would land. Omit when no product area applies.
- `complexity`: `trivial`, `small`, `moderate`, `large`, or `none`
  (resolution-only verdicts).
- `refs`: evidence the assessment already cites, backing the approach.

Required by `run --require-fix-plan`. Rendered in the report next to the
draft. Guidance for separately approved fix work — never a change, proof of
a fix, or permission to close.

## Optional: a priority suggestion (`prioritySuggestion`)

Only when Jira has no priority (the field reads `Undefined`) and only for a
`still_valid` finding:

```json
"prioritySuggestion": {
  "level": "Major",
  "reason": "Every catalog user loses the selected filter and no workaround is recorded.",
  "ref": "https://github.com/example/product/issues/12"
}
```

`level` is one of Blocker, Critical, Major, Normal or Minor, and `ref` must be
evidence the assessment already cites. A ticket that already carries a level is
never revised, so an assessment that suggests one fails at `finish`. The
suggestion renders in the draft comment and the review index; nothing writes it
to Jira.

## Optional: a story points suggestion (`storyPointsSuggestion`)

Only when Jira has no story points estimate:

```json
"storyPointsSuggestion": {
  "points": 5,
  "reason": "The fix spans the validator and its error copy; comparable upload-filter changes landed at five.",
  "ref": "https://github.com/example/product/blob/abc123/attachment-utils.ts"
}
```

`points` must be a positive number and `ref` must be evidence the assessment
already cites. A ticket that already carries points is never revised, so an
assessment that suggests one fails at `finish`. The estimate renders beside the
priority suggestion in the finish summary; nothing writes it to Jira, and the
team's estimate in refinement always wins.

Fix Version proposals stay fix-attached: they are only proposed for `patch` and
`existing_fix` outcomes, where a verified fix exists. An upstream-only fix
establishes no RHDH version by itself — the upstream release drives versioning
once it ships.

## Optional: how much of a fix is proven (`fixEvidence`)

Records scoped progress separately from close recommendations. States:
`not_assessed`, `not_established`, `partial_fix_supported` (positive
evidence of a working subset), `verified_for_stated_scope`. The positive
states need directly-cited claims; a promising merged PR without coverage
proof is not a partial fix. See the discovery reference. Existing inputs
without this block keep the full proof rules above.

## Delivery metadata (`commentPlan`)

Generated, not filled in: `status` (`propose`, `suppress`,
`review_required`), `reason`, a stable `reference`, `cooldownDays`,
`commentVisibility` (the restricted-visibility object the host posts and
updates with), and prior-comment data when relevant. Where changed advice
follows an earlier marked request, `followUp` names the prior comment, its completed or
superseded state, and cited proof. Complete Jira comments — not `updated`
timestamps or local folders — are the posting history. Known but unread
customer fields block closure advice; the comment stays `review_required`.

## What a run writes

Open `START-HERE.md` for the current PR queue, other outcomes, verification and Jira drafts. The two phases retain the underlying evidence.

- `01-triage/START-HERE.md` — the decision page: metrics, one row per bug,
  the reading order, and the limits.
- `01-triage/comments/KEY.md` — the exact draft. Finished drafts have spaced Markdown sections, action bullets, a triage reference and an AI attribution. Local artifact links resolve from the comment file in the review bundle. The queue and machine record carry delivery status, including holds and suppression.
- `01-triage/comments/KEY.adf.json` — the same comment as Atlassian Document Format. Post this body through the Jira REST API; pasting the Markdown into the editor loses headings, links and list structure.
- `01-triage/audit/` — `METHOD.md`, `RUN.md`, `release.md`, `selection.json`,
  `manifest.json`, `packets.json`, `assessments/KEY.json` and
  `bugs/KEY.md` (proof, validation, fix plan, owner, next step, limits).
- `02-fixes/` — `README.md`, `AUDIT.md`, and one case per bug
  under `pull-requests/` (code and documentation), `new-bugs/`, `resolution/` or `blocked/`.
  Each triage case contains CASE.md and PLAN.md. Each accepted fix request stores PROPOSAL.md, change.patch, VERIFY.md and its receipt under `events/KEY/REVISION-HASH/`, with separate patch and verification files for each proposed backport. Backport records carry their publication — the opened PR URL, or a hold reason — and a proposed backport without one is refused. The queue links each proposal, including multiple repositories and published backport PRs for a single bug.

After follow-through, `run.json` records each current case, its exact Jira draft and its delivery status. The comment files and queues reflect those results.

`packets.json` retains the original triage snapshot, including the draft at triage time, plus a `meta` block:
release and its evidence link, input paths and SHA-256 hashes, module
hashes, thresholds, counts, delivery policy, collection coverage and
`writes: []`.

## Optional handoff

An assessment may name its primary fix outcome:

```json
"handoff": {
  "outcome": "pull_request",
  "reason": "The fix needs a code change in the product repository."
}
```

Valid outcomes are `pull_request`, `docs`, `new_bug`, `resolution` and
`blocked`. Without it, the tool infers: duplicate/already-fixed/no-longer-valid
and complexity `none` route to `resolution`; `unclear` or a blocked
investigation routes to `blocked`; all-documentation areas route to `docs`;
everything else routes to `pull-requests`. One primary outcome per bug; a
secondary action belongs in `CASE.md`.

Keep private exports and live reports out of the PR. `--evidence` attaches
the collection results and their failures; without it, do not call the
GitHub search complete. The tool records evidence; it never certifies the
release link, the field coverage, the reviewers or the facts.

## Scoring (`evaluate`)

`labels.json` maps keys to `{"verdict": "...", "duplicateOf": "..."}` (the
kept tracker is required for a duplicate label). Use answers established
independently of this run. Strict mode fails on missing coverage, wrong
firm conclusions (including wrong `still_valid`) or wrong close
recommendations. See the verification reference.

## Metrics receipt (`metrics`)

`triage.py metrics --run <root>` writes one receipt per bug under
`01-triage/audit/metrics/`. The receipt measures where the investigation's
time and calls went; it never measures correctness. Structure, top to bottom:

- Identity: `issueKey`, `batchId`, `skillRevision`, `recordSource`
  (`ledger`, `heuristic-title-match` or `packets-only`), `sessions`.
- With `recordSource: packets-only`, the Jira receipt carries the issue key,
  verdict, verification and estimate from the packet. When a Chai (or other
  harness) sidecar is present, the receipt produces the same sanitized
  schemaVersion 5 fields as a measured session-backed receipt. With no
  sidecar nothing was measured, so the sanitized receipt omits the skills
  block entirely rather than publishing default zero counters, and
  `expectedButNotSeen` never appears on an attachment — both stay in the
  local full receipt under `01-triage/audit/metrics/<KEY>.json`.
  `skillRevision` is read from the checkout's `.git`, found by walking up
  from the scripts to the repository root, and an explicit
  `RHDH_BUG_TRIAGE_SKILL_REVISION` (a 40-character sha) wins for runs
  from installed copies with no `.git` beside them. Supported
  sidecar locations (first found wins):
  - `01-triage/audit/metrics/<KEY>.chai.json` — per-key; accepts a direct
    blob or a keyed entry.
  - `01-triage/audit/metrics/chai.json` — shared; only keyed entries
    (`{KEY: {...}}`) are accepted to prevent cross-issue application of an
    unkeyed blob in a batch.
  - `01-triage/audit/chai.json` — same keyed-only rule.

  The sidecar is projected through an explicit schema: only documented
  fields are emitted; the raw sidecar is never passed through. Supported
  fields:
  - `timing` (or a top-level `wallMs`; the aliases `investigationMs`,
    `investigationElapsedMs`, and `investigationElapsedSeconds` —
    multiplied by 1000 — are also accepted): `{wallMs, idleMs, modelMs,
    toolMs, toolQueueMs}`. When all four decomposition fields are present,
    their sum must equal `wallMs` within 100 ms (the same reconciliation
    the session-backed path enforces). Missing components stay `null`;
    measured zero is preserved as `0`.
  - `turns`: `{count}` or a plain integer.
  - `tokens`: `{input, output, cacheRead, cacheWrite}`. Only these four
    keys are accepted; unknown counter names are dropped.
  - `toolCalls`: `{count, failed}`.
  - `skills`: projected to schemaVersion 5 shape — per-skill `{role,
    attribution, invocations, turns, calls, turnMs}` with optional `work`
    or `targets` carrying aggregate counts only. Raw call arrays and
    unknown fields are stripped.
  - `expectedButNotSeen`: the prescribed composition with no attributed
    work, overriding the computed default when present.
  - `coverage`, `model`: safe string enrichment.

  The batch totals count measured sessions only.
- `timing`: an exact decomposition with no double counting —
  `wallMs = idleMs + modelMs + toolMs + toolQueueMs`. Model time is turn
  time minus tool execution minus dispatch queue; queue sits inside turn
  time, which sits inside wall time next to idle.
- `turns.count` and `tokens` (input, output, cacheRead, cacheWrite).
- `skills`: one bucket per skill, keyed by the workflow's own names.
  `rhdh-bug-triage` carries `work` labels (code-search, run-artifacts,
  verify, scratch-setup, skill-docs-read, think-only, …) each with targets;
  composed skills (`rhdh-forge`, `rhdh-jira-api`, `rhdh-context`, …) carry
  `targets` directly. Every target holds `totalMs`, `turnMs` and the actual
  `calls` (`{i, tool, ms, what}`), so every level drills into real entries.
  Composed buckets carry `invocations` and an `attribution` note — inferred
  by adapter or work signature when no formal skill invocation happened.
- `expectedButNotSeen`: the prescribed composition with no attributed work.
  Prescribed-but-unused is a signal about the composition, not an absence.
  Local diagnostic only: the sanitized copy attached to Jira omits it,
  because some of these skills apply only in particular circumstances.
- `verification` (`runtimeRequired`, `affectedPathReached`, `stopCode`),
  `verdict`, and `estimate` (`storyPoints`, `storyPointsSuggestion`,
  `confidence`, `confidenceBasis`) copied from `packets.json`. Confidence
  is the citation-strength score, not a probability.
- `attachmentName`: the sanitized copy's filename, `<KEY>-triage-metrics.json`.
  The name is stable per bug, so a re-harvest overwrites the local copy and
  delivery never attaches a second metrics file to a bug that already has
  one (a legacy dated name from an earlier delivery also counts as
  attached).

Invariants are asserted before a receipt is written: the timing
decomposition sums to `wallMs`, skill turns sum to `turns.count`, every
level's call counts sum to its parent, and the number of filed calls equals
the number of recorded calls. The sanitized copy drops sessions, raw
commands and private targets (local paths, scratch directories); it keeps
aggregates, public repository names and the scoring blocks.
