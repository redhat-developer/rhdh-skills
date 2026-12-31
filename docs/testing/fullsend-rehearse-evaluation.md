# Fullsend rehearsal evaluation

The skill was exercised with real OpenCode-hosted workers against the operator
pilot and an unrelated coding fixture. These are local workflow tests, not a
native Fullsend deployment or security certification. The workers used
`enmaas-openai/gpt-6.1-sol`, not the operator harness's configured `opus` model.

Use [the local test guide](fullsend-rehearse.md) to install and rerun the skill.
Raw logs, task inputs, worker outputs, and per-attempt reports remain in private
temporary workspaces rather than being copied into this repository.

## Real operator nightly: correct human handoff

The executed control was local commit
`97b37ec2258facbabb1cab617a7c5f795a417d98`, associated with
<https://github.com/rhdh-parasol/rhdh-operator/pull/17>. It includes changes not
pushed to that PR; the recorded remote head was
`136dbeaf18dbc3fdc17ec6265b88fd1412de0227`.

Input was run `37719916746`, attempt `1`, job `113124974273`, the regular nightly
E2E suite. The saved target was `9f034028efa393dcc26f549699ae720d15f71c2b`;
the historical job ran `18127905002813ed7e8499b3f98f2cf6b59d3ae6`.

A fresh worker read the canonical instructions and real saved evidence, diagnosed
an image/manifest incompatibility, and produced a valid `image` result without a
patch. The unchanged schema validator passed. The real production extractor
returned its exact handoff code, `2`, with no publishable candidate. All 52
existing operator pilot regression tests passed. Their fake-tool/local-Git
fixtures are not live cluster or publication evidence.

The historical manifest lacked a CRD needed by the deployed image, while the
saved target already included it. This supports a human handoff rather than an
invented controller patch. Build/Kind/candidate validation was therefore not
reached. Docker was also unavailable; no alternate runtime was silently used.

The run identified a target-workflow issue: the older BYO verifier requires a
patch before reading a legitimate non-fixable result, unlike production's
handoff route. That finding is proposed for the operator PR; the rehearsal did
not edit the operator source or its existing saved workspace.

## Unrelated task: actual agent fix

A temporary repository used a custom `automation/fullsend/` configuration root,
a config-registered agent, and its own output schema. The task was to normalize
labels by trimming, lowercasing, removing blanks, and deduplicating in first-seen
order. Its baseline commit was `cafba0ae06b648242241b627fa65f8231b2d20e5`.

The original tests had three intended failures. A fresh worker authored the
actual fix; all 13 trusted stdlib tests and the unchanged output validator then
passed. The controller supplied neither a patch nor a proposed implementation.
This demonstrates a task unrelated to operator nightlies, not a second example
hardcoded into the installed skill.

## Explicit fault injection: real validation feedback

The positive worker succeeded first try. To test recovery honestly, a separate
scenario deliberately removed a required output field from a preserved copy.
The unchanged validator rejected it. A second fresh worker received that actual
feedback and corrected the output within the fixture's configured two-iteration
`feedback_mode: append` loop. The final selected output was revalidated under a
separate required gate, and all 13 tests passed. The injected failure remains
visible; it is not reported as a spontaneous model error.

An optional pytest cross-check in the first fixture run failed because pytest
was absent from its isolated runtime. That failure was retained. The fixture's
required stdlib tests passed; this repository's separate pytest suite also passed.

## Improvements applied from testing and review

- Transfer selected PR commits explicitly, including commits present only in
  `FETCH_HEAD`, without adding refs to the source repository.
- Reserve required check names for final gates so earlier failed iterations
  remain visible without invalidating a successful selected result.
- Preserve feedback-mode semantics instead of assuming every retry gets errors.
- Freeze the installed skill and record its file digests before running checks;
  reject modified snapshots and mismatched helpers.
- Record explicit non-secret environment inputs, expected exits, output literals,
  and absent candidate paths in receipts.
- Support exact nonzero handoff assertions while retaining the real child exit.
  Tests caught and fixed a receipt-path bug that could overwrite an asserted
  candidate path; regressions now verify preservation after the helper returns.
- Return success when a skipped/blocked note was successfully recorded, without
  allowing the noted stage to satisfy a required passing check.
- Capture initial worker prompts before launch and preserve host launch IDs.
- Filter both Git and check-process environments using an explicit allowlist;
  keep evidence and snapshots owner-only.

Independent review verified the fixes. Behavioral tests also cover path and
symlink rejection, timeouts, control tampering, redaction, clean installation,
and standalone operation without sibling skills or third-party Python packages.

## Final verification

After the improvements, all seven required operator handoff gates passed using
the fixed frozen helper. A second genuinely fresh diagnosis worker ran with a
prompt saved before launch. Its real output was reused unchanged in a newly
prepared workspace when the helper fix arrived; that cutover is an artifact
revalidation, not another inference call. The final route check directly ran
the unchanged extractor and separately verified absent outputs after the helper
returned.

The positive and fault-injection outputs were also revalidated in new frozen
workspaces. Each passed five required checks and all 13 real tests, using the
original worker outputs and IDs. Original artifacts and superseded attempts
were retained unchanged.

- Full repository pytest suite: **2,405 passed**, with 12 existing tar-extraction
  deprecation warnings.
- Focused rehearsal/distribution suite: **86 passed**.
- Ruff lint and formatting, Markdown lint, catalog validation, routing projection,
  and plugin manifest checks passed.
- Project-local skills CLI installation and isolated Python `-I -S` smoke tests
  passed; no host-global skill installation was changed.
- A small independent description-routing evaluation passed 8 positive requests,
  8 near misses, and 4 holdouts. This is not an activation guarantee for every host.

The fixed helper's SHA-256 was
`4a98037c5842dd86e3d9d8ccbb09317c7d4332cdbd0754a32c1af964afbc819c`,
matching the final live-revalidation snapshots. Private reports are retained at:

- `/tmp/opencode/fullsend-rehearse-operator-final.yz8iri5o/report.md`
- `/tmp/opencode/fullsend-rehearse-labels.4vIa7z/revalidate-final-positive/report.md`
- `/tmp/opencode/fullsend-rehearse-labels.4vIa7z/revalidate-final-fault-injection/report.md`

## Limits

No native Fullsend/OpenShell execution, OIDC/provider plumbing, policy enforcement,
configured output scanner, registry publication, Jira write, PR creation, or
shared-cluster operation was exercised. Host workers were cooperatively
restricted, not OS-sandboxed. A schema-valid diagnosis does not prove tests ran;
recorded command evidence provides the separate test results.

No external task writes, global permission changes, or operator source edits
were made. Evidence and disposable clones were retained; no live clusters or
containers need cleanup. Fullsend-specific integration remains the next test
after the pilot is merged into the Parasol repository.
