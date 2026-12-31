# Test a Fullsend PR locally

Ask your coding agent to try your PR with a real example. You get a short
answer in chat. By default the skill leaves your checkout,
GitHub, Jira and shared clusters unchanged.

## Try this branch in OpenCode

From the project where you will start OpenCode, install a project-local copy of
the new skill. Point `SKILLS_REPO` at this checkout:

```bash
SKILLS_REPO=/absolute/path/to/rhdh-skill
npx --yes skills@1.5.22 add "$SKILLS_REPO" \
  --agent opencode --skill fullsend-rehearse --copy --yes
```

The copy installs under `.agents/skills/fullsend-rehearse` in that project; it
does not change global skills. Start a fresh OpenCode session there. After
editing the source skill, repeat the install to refresh the copy.

You need Python 3.9+, Git and a host that can restrict the tools, files and
network available to the worker. Use this prompt with your own PR and run.

```text
Use @fullsend-rehearse on <PR URL> with <failed job URL>.
Use the code from the failed run as the target. Keep external systems
read-only. Did the PR handle this failure correctly? What should I change?
```

For another type of workflow, supply its usual input, such as an issue.
The skill asks about missing choices before it runs code.

When a fix is appropriate, the agent edits a disposable checkout. Git
generates the patch and checks that it applies to the original code. The
workflow tests the patch on a clean copy.

## Read the result

- **Yes** means the required checks passed and the workflow did what you
  expected. Sometimes the right decision is to leave the code alone.
- **No** means a check found a problem. Look for what went wrong and the
  smallest suggested fix.
- **Could not verify** means a required check could not run, for example
  because the host could not isolate the worker.

Security blockers appear first. A local pass cannot verify hosted permissions
or deployment. Choose how much to keep when you ask for a rehearsal.

- **Default** — Get the answer in chat. Completed runs leave no files.
- **Keep report** — Add “keep report” to save one private Markdown file.
- **Debug** — Add “debug” to keep the workspace, logs and any proposed patch.

Interrupted runs can leave temporary files.

## Check changes to the skill

Run `uv run pytest tests/unit/test_fullsend_rehearse.py` from the skills
repository. Reinstall the skill, start a fresh session and try the
[host scenarios](fullsend-rehearse-scenarios.md).

Earlier local runs exercised a real operator handoff, a label cleanup fix
that passed all 13 fixture tests, and recovery after deliberately removing
a required output field. Those runs used substitute workers. They did not
exercise hosted publication or a live cluster.

For the [December 18 failure](https://github.com/Fortune-Ndlovu/rhdh-operator/actions/runs/50346808476),
both saved AI responses passed the format check. Replaying the workflow
checks rejected the first response because it tried to remove required validation.
The second passed because it identified invalid test configuration and left
the operator unchanged.
