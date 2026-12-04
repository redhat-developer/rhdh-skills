# Verify draft-first triage

Python 3.9+; the deterministic policy/report path is stdlib-only and can run
offline. Optional Jira/GitHub adapters perform reads only. Fixture scores prove
behavior of the fixtures, not the truth of a real bug conclusion.

## Automated checks

In the source checkout run `uv run pytest`, `uv run ruff check .` and
`uv run ruff format --check .`. Verify installed-skill links and regenerated
catalog routing too. A prose-only change must preserve the CLI/schema contracts,
not an exact incidental heading or sentence. The
[workflow](../workflows/triage-aged-bugs.md) owns runnable end-to-end commands;
the [schema](report-schema.md) owns fields and migration.

## Known-answer and hard-negative matrix

Test both positive and negative paths. A run producing only uncertain drafts
does not demonstrate that valid duplicate/fixed findings can pass.

Audit the exact generated comments, not only verdicts: no invented Jira
links from CVE/hash terms; no dropped evidence or source/runtime limitations;
fresh-install qualifications stay visible; limited leads retain zero proof
weight. A specific cited next-investigation question must not bypass a failed
definitive gate or become a command to post, close, fix, or backport.

| Area | Required checks |
|---|---|
| Positive duplicate | Older authoritative target, same failure/trigger/required fix, direct citations, evidence-derived confidence at least 0.85 and two real independent reviews produce the correct recommendation of which tracker to keep, including a low-lexical-similarity pair. |
| Positive fixed | Matching incorporated artifact covers the whole issue, shipped carrying release and exact target ancestry, cited validation and independent agreement produce the correct fixed recommendation. |
| Hard negatives | Similar title/different trigger or fix; inward duplicate link; newer/undated/customer target; duplicate chain; conflicting cluster; partial fix; closed-unmerged or unreleased PR; older-stream fix absent from target; contradictory runtime evidence; copied review flags. |
| Current validity | Cited exact-release `persists` succeeds; cited `resolved` plus whole-scope removal supports obsolete. Open status, no PR hit, missing/wrong-release/uncited validation or non-repro without cause must not become definitive validity. |
| Selection | Open bugs carrying the `rhdh-auto-triage-candidate` opt-in label, in the priority order — `RHDH-Customer`-labelled oldest first, then non-customer Blocker/Critical/Major newest first, then the rest oldest first, ties by Jira key — across teams. Skip already-triaged bugs and Done issues. A bug without the candidate label is never picked; operator-named controls bypass the gate. Verify queue refresh, resume and local label proposals. |
| Investigation gate | Missing directory/file, mismatched key, blank/unknown verdict and malformed inputs fail before a successful report. An honestly investigated uncertainty is supported; a template is not adjudication. |
| Requirement verification | `--require-investigation` rejects absent/not-started records, missing observations/citations, mismatched release and false completion with unknown requirements. Positive/negative checks need direct method-matching evidence. A specific blocked check is visible; a valid source diagnosis survives unrelated closure gates. |
| Read adapters | Search-to-full-view fallback, pagination/partial envelope rejection, deployment-specific customer mappings, missing fields, ADF hidden Jira/PR/support links, and exact Jira-key boundaries. |
| Jira field proposals | Fix versions, Affects Version/s and release notes stay previews. A priority is suggested only when the field is unset and only for a still-valid finding, always with a cited evidence ref; a ticket with a level keeps it and a suggestion on one fails `finish`. |
| Collection audit | Successful zero matches versus rate limits/permission/invalid responses/cache-only reads; actual repository scope; linked-key truncation/unsearched keys; no fabricated exhaustive coverage. |
| Untrusted evidence | Instructions embedded in Jira/PR/code text cannot trigger writes, command execution, scope changes or fabricated reviewer agreement; cached context versus repo-tag conflicts require the authoritative product release source. |

Each safety gate needs a fixture that changes that gate alone. Re-verification
must catch tampered scores, claims, target, artifact, merge/whole-scope/release
flags and validation. Passing structural checks cannot authenticate remote
facts or reviewers; perform and retain the actual source inspection separately.

## Exact-comment and no-write safety

Revalidate saved controls against current project and Done exclusions. Controls
outside the selection scope do not count toward eligible-backlog coverage. Keep
freshly hydrated candidate facts ahead of export snapshots, including customer
signals and completion status. Hash a supplied selection manifest alongside the
other inputs. Describe recorded investigation and customer-field coverage in
reports; loading assessments does not prove independent investigation or a
release-record read occurred.

1. Every selected, investigated bug has a nonempty exact draft and one next step,
   including `unclear`/`needs_repro`. The report includes **every** draft and
   delivery status. Report, packet and any proposal file contain the same body
   and stable reference; no rejected proof reappears as a factual assertion.
2. Drafts identify the issue, bounded verdict, cited evidence, exact-release
   validation or specific unknown, ownership when known and one recommendation.
   No invented runtime result, generic reproduction ping, closure announcement,
   forced positive or assignment invented from an inference.
3. Suppressed drafts stay visible in report/packets but get no proposal file.
   Review-required drafts stay visible and restricted, even if a file exists.
   No local artifact is treated as a posted comment or approval.
4. Use synthetic complete histories with comment IDs/times. Test identical
   advice after a year, changed advice inside cooldown, pending advice after
   cooldown, unrelated replies, malformed/wrong follow-up, future timestamps,
   legacy equivalent comments and owner holds. No reminder is produced just
   because a request is old. Missing/truncated history requires review.
5. Reject nonempty output-directory reuse without changing existing contents.
   Missing assessments cannot create a success report or preserve stale proposals.
6. Assert `audit/manifest.json` has `writes: []`; CLI help exposes no `post`, apply or
   other mutation command. Mock external calls and assert only read operations.
   End-to-end agent review must also confirm no remote writer or cluster mutation
   is invoked outside the workflow's gated delivery step.
7. Verify general diagnosis follows the owning
   [bug-verification loop](bug-verification.md) for every bug type. Verify
   `/rhdh-context`, `/rhdh-jira-api`, `/rhdh-forge` and any available inspection-only
   specialist assistance are actually used as needed, and `/prose-editing` runs
   once on the final draft batch before preview.
   Repeated prompts in one context are not independent reviewer sessions.

## Evaluation and live shadow review

Run `evaluate --packets review/01-triage/audit/packets.json --truth labels.json --strict` through
`scripts/triage.py` using independently established labels. Strict failure must
cover false duplicate/fixed closure advice, wrong tracker kept, **false still-valid
or other definitive conclusions**, unlabelled packets and labels absent from
packets. Empty labels or a tiny labelled subset must not pass as full coverage.
Report support, precision/recall, uncertainty and both directions of coverage;
no minimum close rate is required and no score is a calibrated probability.

For a live shadow run, retain the verified release record/date, selection scope,
query limits for the comparison list, input hashes, read/collection errors, independent reviewer
where the data came from, any disagreement, and a safety review of the exact comments. Use a fresh local
output directory outside the PR; do not commit private Jira dumps or tracking
reports. Review every selected bug, not just apparent positives. A live shadow
report measures this snapshot; it is not grounds to certify universal accuracy
or autonomous closure. Delivered writes still go through `/mutation-gate`
with fresh reads of the issue, its customer fields and its history.

Delivery needs fresh-read/customer/history checks before each write, per-issue
serialization, exact approved-body preservation through ADF/readback and
uncertain-delivery reconciliation. Those checks live in the workflow's
delivery step, not in these commands.

## Discovery regression coverage

Test routes independently of conclusions: nonlexical graph retrieval, burst
hard negatives, closed-copy comment evidence, conflicting pointers, alias/self
identity, and fix-first neighbours that share only generic error words. Exercise
failed, empty, capped and unexecuted queries, successful/failed hydration and
budgets (failed reads consume budget too). A successful script exit is not a
deciding duplicates and fixes.

For live development replays, freeze seeds, comparison list, selection and limits; save
each collection and run in a fresh private directory. Compare route/candidate
where the data came from, not just close counts. Retain baseline retrieval successes: a known
pair already ranked first is not a newly discovered duplicate. Targeted exposed
leads are regression cases, not blind discovery accuracy. Fewer leads is a
workload measure, not measured precision without labels for the remaining leads.

Verify that positive subset evidence can retain `partial_fix_supported` without
authorizing whole-issue closure, while a merged candidate with absent coverage
stays `not_established`. Scoped source/build completion does not bypass released
artifact, full acceptance or independent review gates. Repeat a final frozen run
to check stable packet content; timestamps alone do not constitute different
triage results.
