"""Shared primitives for the Jira lint scanner.

The Jira client wrappers, the field helpers that interpret issue payloads, and
the release-calendar parser live here so each bundled file stays small enough
for external security scanners to analyze completely. The rules and the CLI
are in scan.py; this module is imported by it (and by apply.py for the field
aliases).
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

# Shared adapter lives in rhdh-jira-api (requiresSkills dependency).
_jira_api_scripts = Path(__file__).resolve().parents[3] / "reference" / "rhdh-jira-api" / "scripts"
if str(_jira_api_scripts) not in sys.path:
    sys.path.insert(0, str(_jira_api_scripts))

try:
    from jira_rest import JiraClientError, resolve_custom_fields
    from jira_rest import load_email_token as load_jira_email_token
    from jira_rest import request_with_retry as jira_request_with_retry
except ImportError as exc:  # pragma: no cover - exercised only on broken installs
    raise SystemExit(
        "the shared Jira REST adapter (rhdh-jira-api scripts/jira_rest.py) is "
        "missing; rhdh-jira-lint requires the rhdh-jira-api skill"
    ) from exc

# Shared adapter lives in rhdh-jira-api (requiresSkills dependency).
_jira_api_scripts = Path(__file__).resolve().parents[3] / "reference" / "rhdh-jira-api" / "scripts"
if str(_jira_api_scripts) not in sys.path:
    sys.path.insert(0, str(_jira_api_scripts))

try:
    from jira_rest import (  # noqa: E402
        JiraClientError,
        resolve_custom_fields,
        resolve_custom_fields_from_raw,
    )
    from jira_rest import load_email_token as load_jira_email_token  # noqa: E402
    from jira_rest import request_with_retry as jira_request_with_retry  # noqa: E402
except ImportError as exc:  # pragma: no cover - exercised only on broken installs
    raise SystemExit(
        "the shared Jira REST adapter (rhdh-jira-api scripts/jira_rest.py) is "
        "missing; rhdh-jira-lint requires the rhdh-jira-api skill"
    ) from exc

PROJECTS = ("RHIDP", "RHDHPLAN", "RHDHBUGS")
EXCLUDED_STATUSES = ("Closed", "Release Pending")
DOCS_TEAM = "RHIDP - Documentation"
WAIVER_LABEL = "hygiene-waived"
RN_NOT_REQUIRED = "Release Note Not Required"
SEARCH_BOUND = "updated >= -365d"

# Resolved by name against GET /rest/api/3/field. Alternatives cover the naming
# drift seen between the Cloud and legacy instances.
FIELD_NAMES: dict[str, tuple[str, ...]] = {
    "team": ("Team",),
    "size": ("Size", "T-Shirt Size", "T-shirt size"),
    "story_points": ("Story Points", "Story point estimate"),
    "rn_type": ("Release Note Type",),
    "rn_text": ("Release Note Text",),
    "rn_status": ("Release Note Status",),
}

SEARCH_FIELDS = [
    "summary",
    "status",
    "issuetype",
    "priority",
    "components",
    "fixVersions",
    "project",
    "assignee",
    "reporter",
    "parent",
    "labels",
    "description",
    "updated",
]


class ScanError(RuntimeError):
    """A request or configuration failure that must not look like a finding."""

    def __init__(self, message: str, *, status: int | None = None, code: int = 4):
        super().__init__(message)
        self.status = status
        self.code = code


def load_email_token() -> str:
    try:
        return load_jira_email_token()
    except JiraClientError as exc:
        raise ScanError(str(exc), code=3) from exc


def _request(
    path: str,
    credential: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
) -> Any:
    try:
        return jira_request_with_retry(path, credential, method=method, body=body)
    except JiraClientError as exc:
        raise ScanError(str(exc), status=exc.status) from exc


def resolve_fields(credential: str) -> tuple[dict[str, str], list[str]]:
    """Map each logical field to its live custom-field id."""
    try:
        return resolve_custom_fields(credential, FIELD_NAMES)
    except JiraClientError as exc:
        raise ScanError(str(exc), status=exc.status) from exc


def resolve_fields_from_raw(raw: Any) -> tuple[dict[str, str], list[str]]:
    """Map each logical field to its id from a snapshot's field metadata."""
    return resolve_custom_fields_from_raw(raw, FIELD_NAMES)


def load_snapshot(path: str) -> dict[str, Any]:
    """Load and validate a host-prepared snapshot. Fail closed on any gap.

    The snapshot is the host's authenticated fetch, written to a file, so the
    scanner needs no credentials. The contract is in the skill's
    references/snapshot.md: the exact JQL it answers, the raw
    ``GET /rest/api/3/field`` metadata, and the aggregated search results.
    """
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ScanError(f"snapshot {path} could not be read: {exc}", code=2) from exc
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        raise ScanError("snapshot must be a schema 1 object; see references/snapshot.md", code=2)
    jql = payload.get("jql")
    fields = payload.get("fields")
    issues = payload.get("issues")
    if not isinstance(jql, str) or not jql.strip():
        raise ScanError("snapshot.jql must be the exact query this snapshot answers", code=2)
    if not isinstance(fields, list):
        raise ScanError(
            "snapshot.fields must be the raw field-metadata list from GET /rest/api/3/field",
            code=2,
        )
    if not isinstance(issues, list):
        raise ScanError("snapshot.issues must be the aggregated search results", code=2)
    return payload


def _search_enhanced(
    credential: str, jql: str, fields: list[str], page_size: int, limit: int
) -> tuple[list[dict[str, Any]], bool]:
    issues: list[dict[str, Any]] = []
    next_token: str | None = None
    while True:
        body: dict[str, Any] = {"jql": jql, "maxResults": page_size, "fields": fields}
        if next_token:
            body["nextPageToken"] = next_token
        payload = _request("/rest/api/3/search/jql", credential, method="POST", body=body)
        batch = payload.get("issues") or []
        issues.extend(batch)
        next_token = payload.get("nextPageToken")
        if len(issues) >= limit:
            return issues[:limit], True
        if not next_token or payload.get("isLast"):
            return issues, False


def _search_classic(
    credential: str, jql: str, fields: list[str], page_size: int, limit: int
) -> tuple[list[dict[str, Any]], bool]:
    issues: list[dict[str, Any]] = []
    start_at = 0
    while True:
        body = {"jql": jql, "startAt": start_at, "maxResults": page_size, "fields": fields}
        payload = _request("/rest/api/3/search", credential, method="POST", body=body)
        batch = payload.get("issues") or []
        issues.extend(batch)
        start_at += len(batch)
        if len(issues) >= limit:
            return issues[:limit], True
        if not batch or start_at >= int(payload.get("total") or 0):
            return issues, False


def search_issues(
    credential: str, jql: str, fields: list[str], page_size: int = 100, limit: int = 500
) -> tuple[list[dict[str, Any]], bool]:
    """Prefer the token-paginated endpoint, fall back to startAt on rejection."""
    try:
        return _search_enhanced(credential, jql, fields, page_size, limit)
    except ScanError as exc:
        if exc.status not in (400, 404, 410):
            raise
        return _search_classic(credential, jql, fields, page_size, limit)


# --------------------------------------------------------------------------- #
# Field helpers
# --------------------------------------------------------------------------- #


def has_value(raw: Any) -> bool:
    """True when Jira returned something a person would call set."""
    if raw is None:
        return False
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return raw != 0
    if isinstance(raw, str):
        return bool(raw.strip())
    if isinstance(raw, dict):
        if "value" in raw:
            return has_value(raw["value"])
        if "name" in raw:
            return has_value(raw["name"])
        return any(has_value(value) for value in raw.values())
    if isinstance(raw, (list, tuple)):
        return any(has_value(item) for item in raw)
    return bool(str(raw).strip())


def _flatten_adf(node: Any) -> str:
    """Flatten an Atlassian Document Format body to newline-separated text."""
    if isinstance(node, list):
        return "\n".join(_flatten_adf(item) for item in node)
    if not isinstance(node, dict):
        return str(node) if node is not None else ""
    if node.get("type") == "text":
        return str(node.get("text") or "")
    blocks = {
        "doc",
        "paragraph",
        "heading",
        "listItem",
        "bulletList",
        "orderedList",
        "blockquote",
        "codeBlock",
        "tableRow",
    }
    parts: list[str] = []
    for child in node.get("content") or []:
        text = _flatten_adf(child)
        if text:
            parts.append(text)
    separator = "\n" if node.get("type") in blocks else " "
    rendered = separator.join(part for part in parts if part)
    if node.get("type") == "listItem":
        return f"- {rendered}"
    return rendered


def description_text(fields: dict[str, Any]) -> str:
    raw = fields.get("description")
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        return _flatten_adf(raw)
    return ""


def text_nonempty(raw: Any) -> bool:
    """A text field is set when it has content, not when it has structure.

    An empty ADF document is a dict with a `version` key, so `has_value` would
    call it populated. Release Note Text is the field where that matters.
    """
    if isinstance(raw, dict) and raw.get("type") == "doc":
        return bool(_flatten_adf(raw).strip())
    if isinstance(raw, str):
        return bool(raw.strip())
    return has_value(raw)


def acceptance_criteria_count(text: str) -> int:
    """Count bullet or numbered items in the acceptance-criteria section."""
    match = re.search(r"acceptance\s+criteria", text, re.IGNORECASE)
    section = text[match.end() :] if match else text
    section = section[:4000]
    return len(re.findall(r"(?m)^\s*(?:[-*]|\d+[.)])\s+\S", section))


def _names(values: Any, key: str = "name") -> list[str]:
    if not isinstance(values, list):
        return []
    return [str(value.get(key)) for value in values if isinstance(value, dict) and value.get(key)]


def team_names(fields: dict[str, Any], team_ids: list[str]) -> list[str]:
    names: list[str] = []
    for field_id in team_ids:
        raw = fields.get(field_id)
        candidates = raw if isinstance(raw, list) else [raw]
        for candidate in candidates:
            if isinstance(candidate, dict):
                for key in ("name", "title", "value"):
                    if candidate.get(key):
                        names.append(str(candidate[key]))
                        break
            elif candidate:
                names.append(str(candidate))
    return names


def is_docs_team(fields: dict[str, Any], team_ids: list[str]) -> bool:
    return any(DOCS_TEAM in name for name in team_names(fields, team_ids))


def is_release_component(fields: dict[str, Any]) -> bool:
    return "Release" in _names(fields.get("components"))


def mention_for(fields: dict[str, Any]) -> dict[str, str] | None:
    """The person the receipt comment should notify: assignee, else reporter."""
    assignee = fields.get("assignee") or {}
    reporter = fields.get("reporter") or {}
    actor = assignee or reporter
    account_id = actor.get("accountId")
    if not account_id:
        return None
    return {
        "accountId": str(account_id),
        "displayName": str(actor.get("displayName") or actor.get("emailAddress") or ""),
        "role": "assignee" if assignee else "reporter",
    }


# --------------------------------------------------------------------------- #
# Release calendar and phases
# --------------------------------------------------------------------------- #


def discover_calendar(explicit: str | None) -> str | None:
    """Resolve the release calendar path.

    The calendar is not a persistent cache. `/rhdh-release-schedule` owns the
    dates; the sweep writes what it returns into a temporary file and passes it
    explicitly. Nothing in the environment or the working directory is picked
    up silently, so a stale file can never stand in for a fresh discovery.
    """
    return explicit


def _iso_date(raw: Any) -> str | None:
    """Accept only a real YYYY-MM-DD. A TBD or a natural-language date is not a date."""
    if not isinstance(raw, str):
        return None
    try:
        return datetime.strptime(raw.strip(), "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        return None


def _normalize_calendar(
    raw: dict[str, Any],
) -> tuple[dict[str, dict[str, str]], list[dict[str, Any]]]:
    """Map either calendar shape onto the three keys the rules need.

    Accepts the `release_calendar.yaml` mapping and the JSON `/rhdh-release-schedule`
    returns, so the skill can discover dates itself instead of requiring a file
    produced outside it. `ga_push` is the GA announce date, never Go/No Go.
    """
    calendar: dict[str, dict[str, str]] = {}
    problems: list[dict[str, Any]] = []
    for version, entry in raw.items():
        if not isinstance(version, str) or not version.strip():
            continue
        if not isinstance(entry, dict):
            problems.append({"version": version, "missing": ["all"], "reason": "not an object"})
            continue
        dates = {
            "feature_freeze": _iso_date(entry.get("feature_freeze")),
            "code_freeze": _iso_date(entry.get("code_freeze")),
            "ga_push": _iso_date(entry.get("ga_push") or entry.get("ga_announce")),
        }
        missing = [key for key, value in dates.items() if not value]
        if missing:
            decided = any(value for value in dates.values())
            problems.append(
                {
                    "version": version.strip(),
                    "missing": missing,
                    "reason": "partly decided" if decided else "not decided",
                }
            )
            continue
        calendar[version.strip()] = {key: str(value) for key, value in dates.items()}
    return calendar, problems


def _calendar_from_json(payload: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Unwrap the two JSON shapes the release skills emit."""
    problems: list[dict[str, Any]] = []
    if isinstance(payload, list):
        releases = payload
    elif isinstance(payload, dict) and isinstance(payload.get("releases"), list):
        releases = payload["releases"]
    elif isinstance(payload, dict) and isinstance(payload.get("releases"), dict):
        return payload["releases"], problems
    elif isinstance(payload, dict):
        return payload, problems
    else:
        raise ScanError("release calendar JSON is not an object or a release list", code=2)

    mapped: dict[str, Any] = {}
    for release in releases:
        if not isinstance(release, dict):
            problems.append({"version": "?", "missing": ["all"], "reason": "not an object"})
            continue
        version = release.get("version") or release.get("name")
        if not version:
            problems.append({"version": "?", "missing": ["version"], "reason": "no version"})
            continue
        mapped[str(version)] = release
    return mapped, problems


def load_release_calendar(
    path: str | Path,
) -> tuple[dict[str, dict[str, str]], list[dict[str, Any]]]:
    """Load the calendar from YAML or the JSON the release skills return.

    Returns the usable entries and the versions that could not be used, so an
    incomplete calendar is reported rather than silently enforcing nothing.
    """
    text = Path(path).read_text(encoding="utf-8")
    stripped = text.lstrip()
    is_json = str(path).lower().endswith(".json") or stripped.startswith(("{", "["))

    if is_json:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ScanError(f"release calendar {path} is not valid JSON: {exc}", code=2) from exc
        raw, problems = _calendar_from_json(payload)
        calendar, more = _normalize_calendar(raw)
        return calendar, [*problems, *more]

    releases: dict[str, dict[str, str]] = {}
    problems: list[dict[str, Any]] = []
    current: str | None = None
    version_key = re.compile(r'^\s{2}"?([0-9][0-9.]*)"?\s*:\s*$')
    date_key = re.compile(r"^\s{4}(feature_freeze|code_freeze|ga_push)\s*:\s*(.*?)\s*$")
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        version_match = version_key.match(line)
        if version_match:
            current = version_match.group(1)
            releases[current] = {}
            continue
        date_match = date_key.match(line)
        if date_match and current:
            value = date_match.group(2).split("#", 1)[0].strip().strip("\"'")
            releases[current][date_match.group(1)] = value
    calendar, more = _normalize_calendar(releases)
    return calendar, [*problems, *more]


def release_phase(
    version: str | None, calendar: dict[str, dict[str, str]], today: date
) -> tuple[str | None, str | None]:
    """Return (phase, boundary-date) exactly as the lint job computes it."""
    if not version or version not in calendar:
        return None, None
    dates = calendar[version]
    try:
        feature_freeze = datetime.strptime(dates["feature_freeze"], "%Y-%m-%d").date()
        code_freeze = datetime.strptime(dates["code_freeze"], "%Y-%m-%d").date()
        ga_push = datetime.strptime(dates["ga_push"], "%Y-%m-%d").date()
    except (KeyError, ValueError):
        return None, None
    if today >= ga_push:
        return "GA Push", dates["ga_push"]
    if today >= code_freeze:
        return "Code Freeze", dates["code_freeze"]
    if today >= feature_freeze:
        return "Feature Freeze", dates["feature_freeze"]
    return "Development", None


def active_versions(calendar: dict[str, dict[str, str]], today: date) -> list[str]:
    return [
        version
        for version in calendar
        if release_phase(version, calendar, today)[0]
        in ("Feature Freeze", "Code Freeze", "GA Push")
    ]
