# Execute with a real agent

Use this reference when the rehearsal has a resolved control commit, target
commit, selected Fullsend task, agreed scope, and enforced execution boundary,
and the configured workflow has reached the agent stage.

## Choose the supported runner

| Available capability | Execution |
| --- | --- |
| Pinned Fullsend and its intended runtime are ready | Prefer native execution for harness fidelity, after reviewing every host/sandbox action. Disabling the post-script alone is not a no-side-effects mode. |
| Host can launch a fresh worker with restricted tools | Prefer it. Give the worker only the selected instructions, target path, non-secret evidence, and output requirements. Record the host/model and worker identifier. |
| User requests a CLI agent and it is ready | Read that installed CLI's `--help` and primary docs. Use its supported noninteractive prompt/file interface and a private session when available. Verify output completion, not just process startup. |
| No separate worker is supported | Use the current agent only if the same execution restrictions are enforced. Otherwise block execution. Mark permitted same-session work as such, not independent instruction-following evidence. |
| No usable agent runner | Record agent execution as blocked. Static inspection and fixture tests are not an agent rehearsal. |

For OpenCode, consult `opencode run --help` and the current documentation at
<https://opencode.ai/docs/cli>. Use the authenticated host's native provider
configuration. Do not print or copy credentials, enable blanket auto-approval,
change global permissions, or assume a CLI flag exists across versions. A shared
agent service may retain its original environment: a clean shell environment
alone does not restrict that service's credentials, connectors, or permissions.

This skill does not claim an alternate agent implements Fullsend's policy engine,
container image, identity, model, output scanner, or event/credential plumbing.
Record each substitution in the plan and final findings. Unknown Fullsend fields
are a compatibility gap, not settings to silently discard.

## Worker context

Supply these concrete facts without rewriting the repository's task rules:

- Exact control and target commits and their separate checkout paths.
- The canonical agent file and any effective included instruction files.
- Selected input identifiers and the evidence locations, with provenance.
- Non-secret configured input names and values, translated sandbox paths, and
  the original output destination/layout.
- The tools and local writes actually permitted by the host, the stop boundary,
  and any unavailable capability that prevents a faithful action.

Have the worker read canonical instructions itself. If those instructions assume
environment variables that the host worker cannot inherit, supply a generated
non-secret context file with that exact mapping and disclose the translation.
If the configured task requires editing, the worker edits only `target/`; the
controller owns `control/`, checks, and evidence outside the worker's writable
mounts. Path names alone do not establish this separation. No worker receives a proposed
answer, a fabricated patch, or permission to override the validator.

## Generate a patch from edits

For a local substitute, give the worker edit access only to allowed source
paths in the disposable `target/`. Keep Git metadata, evidence and output files
outside its write access. Ask it to edit files and return its diagnosis.
If the host cannot safely allow edits, report that patch generation is blocked.
For a handoff, check that the target stayed clean and no patch exists.

After the worker stops, use the frozen helper with the workflow's output path:

```bash
python3 "$workspace/skill/scripts/rehearse.py" patch --workspace "$workspace" \
  --output "output/$run/$iteration/output/candidate.patch"
```

Git captures the working tree, including new non-ignored files, and checks
that the patch applies to the original revision. Keep native runner patches
unchanged. Run the repository's scope checks and scanner, then apply the exact
patch to a separate clean checkout for tests. Never repair a patch or recount
hunks to pass validation. For a retry, start from the same clean revision,
keep the first attempt separate and pass only the configured feedback.

## Validation and feedback

Match the pinned runner's output layout. Some Fullsend versions write per-iteration
patches and result JSON, while extraction happens in a trusted post-step. Inspect
that implementation rather than forcing every task into a nightly-specific
`candidate.patch` format. Capture target diffs only when consistent with the
selected workflow; a handoff can legitimately produce no patch. When Fullsend
sets `FULLSEND_VALIDATED_ITERATION_DIR`, consume that exact output directory.
Do not guess the validated result from the last numbered iteration: validation
may have selected an earlier attempt.

Run the configured validator from the control clone with the expected working
directory. Keep generated output outside that clone; stage a validator's relative
`output/` directory in a separate execution directory if necessary, while invoking
the unchanged script by its absolute control path. Record this path substitution.

When the effective `feedback_mode` is `append`, pass the real validator error as
data and refer to the same canonical instructions. When feedback is disabled or
omitted, retry without injecting validator errors. Resolve these semantics from
the pinned runner rather than assuming retry permission enables feedback.
Respect both what the loop validates and its configured iteration limit. Record
exhaustion or interruption; do not start extra invisible attempts. Build/E2E
feedback is a separate stage unless the workflow explicitly loops over it.

Keep transcript material private and summarize only useful, credential-free
evidence. Common-pattern log redaction is best effort, not a secret scanner.
Review any evidence before sharing it outside the local workspace.
