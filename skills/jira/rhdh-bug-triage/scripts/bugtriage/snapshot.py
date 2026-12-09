"""File-backed, read-only Jira snapshot loader.

The snapshot path loads a host-prepared JSON file and produces the same
``Ticket`` objects and export shapes as the live Jira adapter. It routes
before any live Jira preflight: when ``--snapshot`` is given, no ``acli``
call, Jira search, forge write, PR creation, or Jira-supplied payload
execution ever happens.

Missing or malformed snapshot files fail with a clear error; the loader
never falls back to live Jira.

Snapshot contract
-----------------
The host prepares a JSON file with two required top-level keys:

``snapshot``
    An object describing scope and freshness::

        {
          "source": "offline export from staging Jira",
          "exportedAt": "2026-12-01T00:00:00Z",
          "scope": "RHDHBUGS open bugs with rhdh-auto-triage-candidate label",
          "freshness": "exported within 24 hours of triage run",
          "coverage": "comments may be truncated; customer fields complete"
        }

    All five fields are required strings. ``exportedAt`` must be a parseable
    ISO-8601 timestamp. The host owns their values; the loader validates
    presence and shape only.

``issues``
    A list of issue records in the same shape the REST search envelope or
    ``acli --json`` produces: each record has a ``key`` and either a
    ``fields`` object or flattened field keys. The existing ``model.py``
    normalizer handles both shapes.

``fieldNames``
    Optional ``{customfield_id: "Human Name"}`` mapping, as documented for
    the existing ``--field-names`` flag.

A backlog snapshot adds a ``provenance`` object whose ``parts`` list
describes each partition the host included. See
``references/snapshot-contract.md`` for the full specification.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .model import (
    Ticket,
    extract_issues,
    merge_field_names,
    normalize_export,
    parse_datetime,
    validate_issue_key,
)
from .run import default_jql

# Fields the host's authorized Jira integration must fetch for the export
# snapshot. These are the fields ``model.normalize_issue`` reads; the
# host's integration should request them (or ``*all``) for every issue.
SNAPSHOT_REQUIRED_FIELDS = (
    "summary",
    "description",
    "status",
    "resolution",
    "created",
    "updated",
    "priority",
    "issuetype",
    "components",
    "labels",
    "fixVersions",
    "versions",
    "assignee",
    "reporter",
    "comment",
    "issuelinks",
    # Team field — customfield_10001 on the RHDH Jira tenant.  model.py's
    # normalize_issue reads this to populate ticket.team, which drives
    # stratum_of() grouping and the docs-team routing rule.  When the host
    # omits it the ticket appears unowned, so the field is required rather
    # than discovered at runtime.  The title-only Atlassian Teams directory
    # shape is handled by as_name() (#265).
    "customfield_10001",
)

# Backlog queries: a lightweight open partition for ranking and a closed
# partition for fix-first route. The host uses these through its authorized
# integration; they never run from the workspace.
_BACKLOG_OPEN_JQL = (
    "project IN (RHDHBUGS, RHIDP) AND issuetype = Bug "
    "AND statusCategory != Done "
    "ORDER BY created ASC, key ASC"
)
_BACKLOG_CLOSED_JQL = (
    "project IN (RHDHBUGS, RHIDP) AND issuetype = Bug "
    "AND statusCategory = Done AND fixVersion IS NOT EMPTY "
    "ORDER BY updated DESC, key DESC"
)


def snapshot_query_spec(*, key: str = "") -> Dict[str, Any]:
    """Return the queries and field list for host-driven snapshot preparation.

    The host retrieves this spec programmatically (``triage.py query --json``)
    so it never hardcodes the candidate query. The queries are single-sourced
    from ``run.default_jql`` and the backlog constants above.

    When *key* is provided, the spec describes a single-issue fetch instead
    of the batch candidate query. The host uses the key-specific JQL through
    its authorized integration and writes the result as a snapshot. The
    offline consumer restricts triage selection to only that key.
    """
    if key:
        validate_issue_key(key)
        return {
            "mode": "single_key",
            "key": key,
            "jql": f"key = {key}",
            "requiredFields": list(SNAPSHOT_REQUIRED_FIELDS),
            "backlogOpenJql": _BACKLOG_OPEN_JQL,
            "backlogClosedJql": _BACKLOG_CLOSED_JQL,
            "backlogSearchFields": (
                "key,summary,description,status,labels,issuetype,assignee,priority,reporter"
            ),
            "note": (
                f"Fetch only {key} through the host's authorized read-only "
                "Jira integration. The offline consumer restricts selection "
                "to this key; the backlog queries supply comparison data only. "
                "Write results as snapshot JSON per the contract in "
                "references/snapshot-contract.md."
            ),
        }
    return {
        "mode": "batch",
        "jql": default_jql(),
        "requiredFields": list(SNAPSHOT_REQUIRED_FIELDS),
        "backlogOpenJql": _BACKLOG_OPEN_JQL,
        "backlogClosedJql": _BACKLOG_CLOSED_JQL,
        "backlogSearchFields": (
            "key,summary,description,status,labels,issuetype,assignee,priority,reporter"
        ),
        "note": (
            "Run these queries through the host's authorized read-only "
            "Jira integration. Write results as snapshot JSON per the "
            "contract in references/snapshot-contract.md. A bounded "
            "search must record its limit in the snapshot coverage "
            "field; do not silently treat bounded results as exhaustive."
        ),
    }


class SnapshotError(RuntimeError):
    """The snapshot file is missing, malformed, or incomplete."""


def _require_str(obj: Dict[str, Any], key: str, context: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SnapshotError(f'{context} requires a nonempty string "{key}"')
    return value


def _validate_metadata(document: Dict[str, Any]) -> Dict[str, str]:
    """Validate the ``snapshot`` metadata block and return it."""
    meta = document.get("snapshot")
    if not isinstance(meta, dict):
        raise SnapshotError(
            'snapshot file must contain a "snapshot" object with source, '
            "exportedAt, scope, freshness, and coverage"
        )
    result = {}
    for field in ("source", "exportedAt", "scope", "freshness", "coverage"):
        result[field] = _require_str(meta, field, "snapshot metadata")
    parsed = parse_datetime(result["exportedAt"])
    if parsed is None:
        raise SnapshotError(
            f"snapshot metadata exportedAt is not a valid ISO-8601 timestamp: "
            f"{result['exportedAt']!r}"
        )
    return result


def _load_json(path: str) -> Dict[str, Any]:
    """Load a JSON file, failing clearly on missing or malformed input."""
    resolved = Path(path)
    if not resolved.is_file():
        raise SnapshotError(f"snapshot file does not exist: {path}")
    try:
        with resolved.open(encoding="utf-8") as handle:
            document = json.load(handle)
    except json.JSONDecodeError as error:
        raise SnapshotError(f"snapshot file is not valid JSON: {error}") from error
    except OSError as error:
        raise SnapshotError(f"cannot read snapshot file: {error}") from error
    if not isinstance(document, dict):
        raise SnapshotError("snapshot file must contain a JSON object at the top level")
    return document


def load_snapshot_export(
    path: str,
    field_names: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Load and validate a host-prepared export snapshot.

    Returns the same ``{issues, fieldNames, provenance}`` shape as
    ``jira.export_from_acli`` so downstream commands consume it unchanged.
    """
    document = _load_json(path)
    metadata = _validate_metadata(document)

    # Validate issues using the existing extractor
    try:
        issues = extract_issues(document)
    except ValueError as error:
        raise SnapshotError(f"snapshot issues are invalid: {error}") from error
    if not issues:
        raise SnapshotError("snapshot contains no issues")

    merged_names = merge_field_names(
        document.get("fieldNames") if isinstance(document.get("fieldNames"), dict) else None,
        field_names,
    )

    # Normalize to verify every record is well-formed
    try:
        tickets = normalize_export(document, merged_names)
    except ValueError as error:
        raise SnapshotError(f"snapshot issue normalization failed: {error}") from error

    # Track team field coverage so downstream routing proposals can
    # distinguish "team not fetched" from "team genuinely unset".  When
    # the snapshot omits customfield_10001 for a ticket, that ticket's
    # team reads as "" — the same value as an explicitly unassigned bug —
    # and an unchecked routing proposal would incorrectly suggest a team.
    #
    # Per-ticket status (on ticket.read_gaps, scoped to snapshot only):
    #   - key present with a usable value  → team assigned, no gap
    #   - key present with null/empty      → team unassigned, no gap
    #   - key absent from payload          → team unknown, gap recorded
    _team_keys = ("customfield_10001", "team")

    def _issue_payload(issue: Dict[str, Any]) -> Dict[str, Any]:
        fields = issue.get("fields")
        return fields if isinstance(fields, dict) else issue

    team_fetched_count = 0
    for issue in issues:
        payload = _issue_payload(issue)
        present = any(k in payload for k in _team_keys)
        if present:
            team_fetched_count += 1
        # Mark every issue so normalize_issue knows it is on the
        # snapshot path and can recompute the team state from the
        # actual payload.  True = absent, False = present.
        issue["_snapshotTeamAbsent"] = not present

    team_coverage = (
        "complete"
        if team_fetched_count == len(issues)
        else "absent"
        if team_fetched_count == 0
        else "partial"
    )

    return {
        "issues": issues,
        "fieldNames": merged_names,
        "provenance": {
            "adapter": "snapshot",
            "snapshotPath": str(Path(path).resolve()),
            "snapshotSource": metadata["source"],
            "snapshotExportedAt": metadata["exportedAt"],
            "snapshotScope": metadata["scope"],
            "snapshotFreshness": metadata["freshness"],
            "snapshotCoverage": metadata["coverage"],
            "searchComplete": True,
            "searchCount": len(issues),
            "fullReadCount": len(issues),
            "commentsFetchedCount": sum(t.comments_fetched for t in tickets),
            "commentsCompleteCount": sum(t.comments_complete for t in tickets),
            "customerFieldsCompleteCount": sum(t.customer_fields_complete for t in tickets),
            "customerFieldCoverage": (
                "mapped-fields-complete"
                if tickets and all(t.customer_fields_complete for t in tickets)
                else "unknown"
            ),
            "teamFieldCoverage": team_coverage,
        },
    }


def load_snapshot_backlog(
    path: str,
    field_names: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Load and validate a host-prepared backlog snapshot.

    Returns the same ``{issues, fieldNames, provenance}`` shape as
    ``jira.build_backlog`` so downstream commands consume it unchanged.
    """
    document = _load_json(path)
    metadata = _validate_metadata(document)

    try:
        issues = extract_issues(document)
    except ValueError as error:
        raise SnapshotError(f"snapshot backlog issues are invalid: {error}") from error
    if not issues:
        raise SnapshotError("snapshot backlog contains no issues")

    merged_names = merge_field_names(
        document.get("fieldNames") if isinstance(document.get("fieldNames"), dict) else None,
        field_names,
    )

    # Accept host-provided provenance parts if present
    host_provenance = document.get("provenance")
    parts: List[Dict[str, Any]] = []
    if isinstance(host_provenance, dict) and isinstance(host_provenance.get("parts"), list):
        parts = host_provenance["parts"]

    return {
        "issues": issues,
        "fieldNames": merged_names,
        "provenance": {
            "adapter": "snapshot",
            "asOf": metadata["exportedAt"],
            "snapshotPath": str(Path(path).resolve()),
            "snapshotSource": metadata["source"],
            "snapshotScope": metadata["scope"],
            "snapshotFreshness": metadata["freshness"],
            "snapshotCoverage": metadata["coverage"],
            "parts": parts
            or [
                {
                    "level": "snapshot",
                    "count": len(issues),
                    "gaps": metadata["coverage"],
                }
            ],
            "coverage": (
                "host-prepared snapshot; scope and freshness are declared, "
                "not verified by the loader"
            ),
        },
    }


def load_snapshot_tickets(
    path: str,
    field_names: Optional[Dict[str, str]] = None,
) -> List[Ticket]:
    """Load a snapshot export and return normalized ``Ticket`` objects.

    The ``_snapshotTeamAbsent`` annotation set by ``load_snapshot_export``
    survives serialization and is picked up by ``normalize_issue``, so
    per-ticket team gaps appear on the returned Ticket objects.
    """
    document = load_snapshot_export(path, field_names)
    return normalize_export({"issues": document["issues"], "fieldNames": document["fieldNames"]})
