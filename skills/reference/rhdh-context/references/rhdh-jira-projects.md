## Purpose

Single source of truth for RHDH Jira projects — their keys, purpose, and which
skill domains operate on them.

## Projects

| Key | Full name | Purpose | Domains |
|---|---|---|---|
| RHIDP | Red Hat Internal Developer Platform | Engineering work: bugs, features, epics, stories, tasks. Canonical source for fix-version metadata when the version exists here. | jira, release, ci, plugins |
| RHDHPLAN | Red Hat Developer Hub Planning | Planning Features: release milestones, PI tracking, release-level Epics. Second canonical source for fix-version metadata. | jira, release |
| RHDHBUGS | Red Hat Developer Hub Bugs | Customer-facing defects and CVEs triaged from support cases. Third canonical source for fix-version metadata. | jira, release |
| RHDHSUPP | Red Hat Developer Hub Support | Support case tracking and customer escalations. Holds one `x.y` stream version per shipped `x.y.0` release, mirrored by `rhdh-release-fixversions` so support-case issues can carry their reported version (support cases report versions without a z-stream). | jira, release |

## Fix-version canonical order

When the same fix-version name exists in more than one project, metadata
(description, dates, released/archived flags) is taken from the first project
that defines it: **RHIDP → RHDHPLAN → RHDHBUGS**. Other copies are updated to
match. RHDHSUPP never contributes canonical metadata; `rhdh-release-fixversions`
mirrors each shipped `x.y.0` release into it as an `x.y` stream version.

## Notes

- All four projects live on Atlassian Cloud at `https://redhat.atlassian.net`.
- `acli` can query all four; fix-version CRUD requires the Jira REST API
  (version endpoints are outside `acli`'s supported commands).
- Administer Projects permission is required for fix-version create/update/delete.
