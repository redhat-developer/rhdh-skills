# Security assessment format

Use this reference to serialize the controller's security assessment for
`report --security-file security.json`. The file is workspace-relative and stays
outside the worker's writable boundary. The helper validates its shape and
redacts common credential patterns; it does not perform or attest the review.

## Coverage

Include all four `coverage` areas. Each needs a `status` and nonempty `evidence`
string naming local evidence and its conclusion, or explaining the gap:

| Area | What the evidence must address |
| --- | --- |
| `execution` | Enforced mounts/tool permissions, network, identity, sockets, resources, and separation of worker and controller. Distinguish host-enforced restrictions from cooperative instructions. |
| `outputs` | Candidate changes stay in scope; secrets/private data cannot reach shared output; generated instructions cannot authorize writes; configured scanning is exercised or explicitly unassessed. |
| `evidence` | Selected iteration, input provenance, artifact bindings, baseline/candidate correspondence, and controller-owned checks/receipts. |
| `integrations` | Native Fullsend policies, runtime/model differences, credential plumbing, publication, and any other untested external controls. |

Use `checked` only for the described scope with cited evidence. `blocked` means
a needed check could not run safely or with available capabilities.
`not-assessed` means it was not evaluated. A local substitute does not turn a
native control into `checked`; explain the limit and keep that area incomplete.

## Findings

`findings` is a list, possibly empty. Every item requires:

- `severity`: `critical`, `high`, `medium`, `low`, or `info`, based on impact and
  conditions needed for harm, not on how hard the fix is.
- `confidence`: `confirmed` or `suspected`; cite proof or explain what is missing.
- `status`: `open` or `resolved`. Resolution requires rerun evidence.
- `affected`: file/line or workflow stage.
- `evidence`: local evidence paths and observed versus expected behaviour.
- `impact`: concrete consequence and conditions under which it matters.
- `recommendation`: the smallest supported fix, without bypassing a safety gate.
- `regression_check`: how a later run will show the defect is prevented.

Keep environment blockers and runtime-parity gaps distinct from proven defects
in the assessment. Do not copy raw sensitive material into a finding. Use
synthetic data for negative tests and keep real private evidence local.

For example, an incomplete assessment can honestly contain no findings:

```json
{
  "coverage": {
    "execution": {
      "status": "checked",
      "evidence": "plan.md: reviewed host restrictions and read-only mounts"
    },
    "outputs": {
      "status": "not-assessed",
      "evidence": "No candidate reached the configured output scanner"
    },
    "evidence": {
      "status": "checked",
      "evidence": "evidence/preflight.json: bound original log and exact handoff"
    },
    "integrations": {
      "status": "not-assessed",
      "evidence": "No native policy, identity, Jira write, or publication test"
    }
  },
  "findings": []
}
```

## Interpreting the report

The helper's `status` is the mechanical result of required local command checks.
It is not the security verdict. `security.status` is `not-assessed` when no file
was supplied, `incomplete` for unassessed areas, `blocked` for blocked areas or
open critical/high findings, and otherwise `reviewed`, never `secure`.

`deployment_readiness` is `blocked` for security blockers and `not-established`
otherwise. The helper never returns `ready`: a local command report cannot
establish native Fullsend readiness. Report functional failures and stale
evidence even when the security assessment is complete. Treat this file as a
controller-authored assessment, not an independent scanner result.
