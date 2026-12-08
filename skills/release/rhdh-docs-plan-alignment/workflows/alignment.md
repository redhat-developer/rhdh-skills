# Workflow: Docs plan alignment

Every alignment question starts from `scripts/alignment.py`. Run it, then
narrate what the six sections mean. The script owns every query and every
gap computation; this workflow owns the interpretation.

<prerequisites>

Jira reads use `acli` with a Jira session. When `acli` is missing or a read
fails, the script names the failure; point the user at `/setup-rhdh-skills`
for the Jira route, or invoke `/rhdh-jira-api` for the reads and say which
sections stayed unverified. Never substitute guessed data for a section the
script could not read.

</prerequisites>

<process>

## Step 1: Run the report

```bash
uv run scripts/alignment.py --release {{VERSION}}
```

Ask for the version when the request does not name one; do not default to
the newest release you happen to have seen. `2.2` and `2.2.0` both target
fix version `2.2.0`. Add `--json` when you need the structured rows — for
example to check a Feature whose docs issues are partially labeled, which
the markdown tables roll up.

A full report classifies subtree issues through JQL (`Team[Team]` with the
docs team's cloud id, resolved at runtime) and views only small subsets, so
it finishes in well under a minute or two; progress prints to stderr. The
subtree walk skips Sub-task issues — the docs team scopes work as Epic,
Task, or Story, and the labeled sections read the fix-version query, not the
walk — so a docs sub-task whose entire ancestor chain is eng work is the one
shape this report cannot see.

## Step 2: Present the six sections, worst first

Present them in the order the script prints them. The first four are the
forensics; the last two show what docs actually committed to. Resolved and
dropped issues (any resolution set — Done, Obsolete, Duplicate, Won't Do)
are excluded everywhere: the lists are open work. Completed docs work still
counts as evidence a Feature was engaged, so a Feature whose docs finished
is not reported as a gap.

| Section | What it means when it is non-empty |
|---|---|
| Doc-impacted Features with no docs work | Engineering committed a documented feature, but no docs-team issue exists anywhere under it. Usually nobody ran the Jira UI action **Feature → More → Create Doc EPIC from RHDHPlan** — an agent cannot run it; say so and name the Feature lead as the person who can. When a row names unattributed subtree issues (no Team set), the scan cannot tell whether they are docs work — present them as unverified, not as confirmation that docs never engaged. |
| Open docs work with no label | Docs engaged — there is a docs epic or issue under the Feature — but no *open* docs issue carries `must-have` or `nice-to-have`, so open work is not in the docs plan. A label on already-completed work does not clear this: new unlabeled work is drift. |
| Docs-team Features stuck on the candidate label | The docs team's own feature requests carry `rhdh-X.Y-candidate` but never received the fix version — the commit step of the planning process stalled or is slow. |
| Labeled docs issues attached to nothing in the plan | Docs scoped work (`must-have`/`nice-to-have`, fix version set) whose parent chain reaches no in-plan Feature — work that escaped containment, often under a de-scoped or never-committed Feature. |
| Must-have / Nice-to-have | The docs team's committed plan for the release. No narration needed beyond the tables. |

## Step 3: Narrate the misses

Lead with the highest-priority rows, not the section order alone: a Blocker
feature with no docs work outranks a Minor one. Use the priority column to
say how important the work was deemed — an unlabeled docs epic under a
Blocker feature is a release-note risk, under a Minor feature it is hygiene.
When a section is empty, say so in one line; silence reads as a gap in the
report rather than a clean result.

Never soften a gap into a plan of action: this skill reports, it does not
file, comment, or transition. Point the user at `/rhdh-jira-update` or
`/rhdh-jira-create` when they want to act on a row.

Each section header carries a `Population:` line linking the Jira search
that re-runs its defining query, plus a note where a determination is
structural (the subtree walk) rather than a single query. Keep those lines
in the answer — they are how the reader validates the counts.

## Step 4: Carry the caveats

The script prints a Caveats section when a query hit its result limit, the
subtree walk stopped at its depth cap, or an issue could not be read. Repeat
those caveats in the answer: a truncated count is a floor, not a total; a
depth-capped Feature may hold deeper docs work the walk never classified;
and an unreadable issue's docs work may be missed. An issue with no priority
set displays as `Undefined` — report it as unset, never as low.

</process>

## Completion

Every section presented with its count, every row carrying its Jira link and
parent Feature, the read timestamp stated, and the caveats carried through.
