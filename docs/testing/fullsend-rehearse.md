# Test a Fullsend workflow locally

`fullsend-rehearse` uses a repository's own Fullsend instructions and validators,
with a real coding agent when the workflow reaches diagnosis or editing. It leaves the source checkout unchanged and saves a
separate rehearsal workspace. Default runs do not create Jira issues, push
branches, open pull requests, or change shared clusters.

## Try this branch in OpenCode

From the project where you will start OpenCode, install a project-local copy of
the new skill. Point `SKILLS_REPO` at this checkout on `feat/fullsend-rehearse`:

```bash
SKILLS_REPO=/absolute/path/to/rhdh-skill
npx --yes skills@1.5.22 add "$SKILLS_REPO" \
  --agent opencode --skill fullsend-rehearse --copy --yes
```

The copy installs under `.agents/skills/fullsend-rehearse` in that project; it
does not change global skills. Start a fresh OpenCode session there. After
editing the source skill, repeat the install to refresh the copy.

To retest scope clarification, start with the PR and let the skill discover
the available workflows and task inputs without selecting a failed run for you:

```text
Use @fullsend-rehearse on my local parasol-operator/rhdh-operator checkout
associated with https://github.com/rhdh-parasol/rhdh-operator/pull/17.
Keep external systems read-only. Resolve the workflow revision, evidence
source, target revision, and intended outcome with me before execution.
Report security findings, functional improvements, and validation gaps.
```

The skill should ask about material choices left open by this request. The fork
PR may supply workflow changes while upstream Actions supplies the task evidence;
these are separate choices, not mutually exclusive sources. If the request names
an exact control commit, input repository/run/attempt/job, target revision, and
allowed operations, it should summarize them without repeating answered questions.
Discovery may proceed read-only while scope questions remain, but execution waits.

The chosen failure is not guaranteed to warrant a code patch. A supported human
handoff is an honest result; missing Docker or unreproducible historical inputs
must not become a passing fix validation.
If an input guard stops before the agent, verify that route without launching one.
Without enforceable isolation, execution stays blocked; a private HOME or a prompt
asking the worker to behave is not an execution boundary.

For another repository, replace the repository/ref and task input. The skill
discovers the configured agent, custom config directory, output contract,
validation loop, and workflow stages instead of requiring nightly-specific
files or classifications.

## Inspect the result

The skill returns the workspace path. It contains the execution plan, a frozen
copy of the skill, separate control and target clones, per-check logs and receipts, `report.json`,
`report.md`, and the controller's `findings.md` and `security.json` assessments. Inputs and raw transcripts
stay local; review evidence before sharing it.

A passing local report means the declared required checks passed. It does not
prove Fullsend authentication, sandbox policies, output scanning, or hosted
workflow wiring. The report must identify those substitutions and untested
stages separately.

Final checks record target content and bind settled input/output paths through
`check --bind-path <workspace-relative-path>` (repeat for each artifact). A change
during validation fails the check; changes after a final required check make its
receipt stale at report time. Expected-missing candidate paths can also be bound.
Ignored target build files are excluded from automatic target snapshots, so bind
them explicitly if they are validation evidence. Bind selected output directories
only after the worker/extraction stage has finished writing them.
For guards depending only on original evidence, use `--input-only` together with
explicit bound inputs. This preserves their result across legitimate worker
edits, while still detecting replacement of the evidence. Code validation keeps
the default target binding.

The controller supplies `report --security-file security.json` using the format
in the skill's `references/security-review.md`. Reports separate command results,
security coverage, and deployment readiness. Open critical/high findings or
blocked security coverage block readiness, even when functional checks passed.
Omitting the file produces `not-assessed`, never an implicit security pass.
Native integration gaps remain unassessed; the helper never declares deployment
`ready` from local checks alone.

Existing rehearsal workspaces keep their frozen older helper. Start a fresh
attempt to test this version; do not replace historical snapshots or receipts.

## Developer checks

```bash
uv run pytest tests/unit/test_fullsend_rehearse.py tests/unit/test_fullsend_rehearse_catalog.py
uv run pytest
uv run ruff check .
uv run ruff format --check .
python3 scripts/validate_skill_catalog.py --root . --json
python3 skills/meta/ask-rhdh/scripts/render_routes.py --check
python3 scripts/generate_plugin_manifest.py --check
```

The behavioral tests exercise real subprocesses and disposable Git repositories:
revision isolation, fetched-only PR commits, environment filtering, private
output, path rejection, timeout handling, validation failure, bounded retry
reporting, exact expected-exit/output assertions, immutable skill snapshots,
target/artifact freshness, security-assessment validation and reporting, and
standalone installation. They do not replace live agent rehearsals
or an actual Fullsend deployment test.

Use [the scenario evaluations](fullsend-rehearse-scenarios.md) to check the
conversation and safety decisions with a real host. These cases are not prose
substring tests and are not claimed as passed merely because unit tests pass.

The initial SkillSpector 2.13.7 static scan completed with caveats and no high
findings after environment inheritance was narrowed to an explicit allowlist.
Unsuppressed medium warnings cover subprocess execution, allowed environment
values flowing to subprocesses, and unknown host tool permissions. These remain
review obligations: commands use structured arguments with `shell=False`, but
the helper deliberately executes reviewed repository code and is not a sandbox.
No broad tool preapproval or scanner suppression was added to obtain a clean
score. Provider/runtime security still needs the real Fullsend test.
