# Fix version fields and sync rules

## Projects in scope

| Project | Role |
|---|---|
| RHIDP | Canonical metadata when the version exists here |
| RHDHPLAN | Planning Features; second canonical source |
| RHDHBUGS | Defects and CVEs; third canonical source |
| RHDHSUPP | Derived stream mirror: one `x.y` version per shipped `x.y.0` release; never canonical, never pruned |

## RHDHSUPP stream versions

Support cases report versions without a z-stream (`1.10`, `2.1`, `1.9`), so
RHDHSUPP holds one version per y-stream. Each **shipped** `x.y.0` release in
the managed projects is mirrored there as `x.y`. A stream has shipped when a
patch version (`x.y.1` or later) exists or the `.0` is marked released —
support cases never arrive before GA, so future releases get no mirror, and
an archived-but-never-released `.0` (a stream we are not doing) gets none
either:

- The mirror copies the canonical `x.y.0` metadata (description, dates,
  `released`/`archived`) with the name swapped to `x.y`.
- `plan`/`ensure x.y.0` emit the RHDHSUPP create or update alongside the
  managed operations once the stream has shipped; plan rows carry
  `mapped_from` naming the release. A plan that itself marks the `.0`
  released (`ensure --released`) ships the mirror in the same plan. Before
  that, no RHDHSUPP operation or view appears.
- z-stream releases (`1.9.7`) never touch RHDHSUPP — the mirror belongs to
  the `x.y.0` row.
- RHDHSUPP is never a canonical source, and prune never deletes its versions.
  `diff` reports RHDHSUPP-only names under `supp_only_versions`.
- `status`, `ensure`, and `plan --names` accept bare stream names: `2.1`
  addresses the `2.1.0` release.
- Backfill rides plan scope: `--include-released` (recent GA window) or
  `--all-versions` (every historical stream) adds the missing RHDHSUPP
  creates for shipped streams in scope.
- Missing Administer Projects on RHDHSUPP skips only its operations at
  `apply`; the managed projects still sync. `close-check` reports the stream
  version (`supp_stream`) as a warning for shipped streams, never a close
  blocker.

## Canonical metadata

When the same version **name** exists in more than one project, metadata is taken
from the first project in this order that defines it: **RHIDP → RHDHPLAN →
RHDHBUGS**.

Other projects are updated to match: `description`, `startDate`, `releaseDate`,
`released`, `archived`.

Version **names** are matched case-sensitively, exactly as Jira stores them (for
example `1.11.0`, not `RHDH 1.11`).

## Fields

| Field | REST key | Notes |
|---|---|---|
| Name | `name` | Primary key across projects; must match exactly |
| Description | `description` | Optional text |
| Start date | `startDate` | `YYYY-MM-DD` |
| Release date | `releaseDate` | `YYYY-MM-DD`; set when marking released |
| Released | `released` | Boolean |
| Archived | `archived` | Prefer archiving over deleting when issues remain |

## Lifecycle state (per project)

Each fix version in a project is reported as exactly one lifecycle value:

| Lifecycle | Meaning |
|---|---|
| `unreleased` | `archived` is false and `released` is false — active/upcoming work |
| `released` | `released` is true and `archived` is false — GA or shipped stream |
| `archived` | `archived` is true — hidden from default pickers; takes precedence over `released` |

`list`, `status`, and `diff` all surface `lifecycle` per project. `diff` and `status`
also report `canonical_lifecycle` from the canonical project and whether each copy
`lifecycle_matches` it.

## Version scope (default for list, diff, and plan)

Bulk commands default to **unreleased** versions only — the set release managers
maintain day to day (create missing peers, fix drift, mark released).

Widen scope when the human asks for historical GA work:

| Flag | Scope |
|---|---|
| *(default)* | Any version with at least one unreleased copy |
| `--include-released` | Unreleased plus released/archived dated within **365 days** |
| `--all-versions` | Full inventory |
| `--within-days N` | Changes the date cutoff used with `--include-released` |

A version is in the `--include-released` window when any in-scope copy is
unreleased, or released/archived with a `releaseDate` or `startDate` on or after
the cutoff. Undated released/archived versions stay omitted unless
`--all-versions` is passed. `status VERSION`, `ensure VERSION`, and
`plan --name` are never scoped — they always answer for the name you gave.

```bash
uv run scripts/fixversions.py list --json
uv run scripts/fixversions.py diff --json --include-released --within-days 180
uv run scripts/fixversions.py list --json --all-versions
```

## Release Feature date doc

Before `plan` or `ensure` builds create/update operations, the CLI looks up the
matching **RHDHPLAN release Feature** (`component = Release`, summary exactly
`RHDH VERSION Release`, for example `RHDH 1.9.8 Release`) **only when the
canonical startDate or releaseDate is still empty** (or the version is being
created from scratch). A Feature is accepted when its summary is exactly the
convention, or when its fixVersion carries the version and its summary names
the version and calls it a release — structured fixVersion data survives
variant titles that text matching cannot. Anything else is treated as
absent: dates stay empty rather than
coming from a lookalike release, `close-check` reports no matching Feature,
and the next-z-stream prompt offers to create one; check for an existing
Feature with a variant title before creating a duplicate. It parses the
milestone table in that issue's description — the same source
`/rhdh-release-schedule` uses. Versions that already have both dates skip the
lookup. Pass `--no-release-doc` to skip all lookups.

When `startDate` or `releaseDate` on the target metadata is still empty:

| Fix version field | Milestone tried (in order) |
|---|---|
| `releaseDate` | GA Announce, then Go/No Go & Push, from the version's own Feature |
| `startDate` | Code Freeze of the **prior release's** Feature |

`startDate` comes from the prior release's Code Freeze. The prior release of
a patch (`x.y.z`, z ≥ 1) is the previous patch in the same stream, or the
`.0` for the first patch. The prior release of a stream release (`x.y.0`) is
the nearest preceding stream that is not abandoned; a stream whose every
version is archived without release does not count. When the prior release
or its Code Freeze is missing or TBD, `startDate` stays empty.

CLI flags (`--release-date`, `--start-date`) and values already on the canonical
fix version win. TBD cells are skipped. The plan records `date_sources` on each
operation when a field came from a release Feature (for example
`RHDHPLAN-1634 (GA Announce)` or `RHDHPLAN-8888 (prior code freeze)`).

Pass `--no-release-doc` to skip the lookups.

## Closing the release Feature

Before transitioning the RHDHPLAN release Feature to **Closed**, run
`close-check VERSION`. The check confirms:

- A release Feature issue exists for the version (warning only if missing).
- The fix version is present in RHIDP, RHDHPLAN, and RHDHBUGS.
- Every copy is in the **released** lifecycle (`released` true, not archived).

When fix versions are still unreleased, use `ensure VERSION --released` (and
`--release-date` when known) to build an update plan, pass `/mutation-gate`, then
`apply`. Only close the release Feature after `close-check` reports
`ready_to_close_release_feature: true`.

### Next z-stream after close-out

For patch releases (`1.9.8`, `1.10.3`, …), `close-check` bumps the patch to
the next version and checks whether the RHDH **y-stream** (`1.9`, `1.10`, …)
is still supported via the Product Life Cycles API.

When support continues and the next patch lacks a fix version or release
Feature, the report sets `prompt_user: true`. Ask whether to create:

1. **Fix version** in all three projects — `ensure NEXT --json` (highest
   priority; engineering assigns issues to it immediately).
2. **RHDHPLAN release Feature** — `/rhdh-jira-create`, `Feature`, component
   `Release`, summary `RHDH NEXT Release`.

Pass `--skip-next-stream` on `close-check` to omit this follow-up.

## Create

`plan` emits `create` when the version name exists in at least one in-scope
project but is missing from another. The new version copies canonical metadata,
then applies release-doc dates for any empty date fields.

When the version exists in only one project (orphan), create ops are tagged
`orphan: true` with `decision: create_peers`, and the plan top-level `decisions`
array explains the choice. Default is create missing peers.

`ensure NAME` / `plan --names a,b` create the version in every project when it is
missing everywhere, or fill in missing projects when it exists in at least one.
Override flags (`--release-date`, `--start-date`, …) apply to every named version.

## Update

`plan` emits `update` when the version exists in a project but any synced field
differs from canonical.

## Delete and prune

Deletes are never implied by a plain `plan`. Pass `--prune` to include `delete`
operations for orphan versions (`decision: delete_orphan`). Confirm the plan
`decisions` list before apply.

Before delete, the CLI counts issues with that fix version. When the count is
non-zero, pass `--move-issues-to OTHER_VERSION` on `apply`, or archive instead.

## Related automation

Jira automation may cascade fix-version changes from Features to child Epics.
That behaviour affects **issues**, not project version lists. Read the Jira API
reference skill workflow rules before changing issue fix versions in the same
session.
