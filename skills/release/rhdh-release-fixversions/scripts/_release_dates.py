"""Read milestone dates from the RHDHPLAN release Feature description."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

# Shared ADF milestone parsing lives in rhdh-jira-api (requiresSkills dependency).
_jira_api_scripts = Path(__file__).resolve().parents[3] / "reference" / "rhdh-jira-api" / "scripts"
if str(_jira_api_scripts) not in sys.path:
    sys.path.insert(0, str(_jira_api_scripts))

_scripts_dir = Path(__file__).resolve().parent
if str(_scripts_dir) not in sys.path:
    sys.path.insert(0, str(_scripts_dir))

from _stream_versions import expand_stream_name, release_feature_summary  # noqa: E402
from adf_milestones import extract_milestone_dates  # noqa: E402

JIRA_BROWSE_BASE = "https://redhat.atlassian.net/browse"


def release_feature_jql(version: str) -> str:
    """Candidate JQL for a release Feature.

    Jira JQL has no exact-match operator for summary (`=` silently returns
    nothing), so this is tokenized text search: `summary ~ "1.0.0"` matches
    "RHDH 2.1.0 Release" as well. That is acceptable because candidates are
    only candidates — pick_release_issue accepts only the exact conventional
    summary or a fixVersion-confirmed variant before anything is used.
    """
    return (
        "project = RHDHPLAN AND issuetype = Feature AND component = Release "
        f'AND summary ~ "{version}" ORDER BY created DESC'
    )


def _summary_names_version(summary: str, version: str) -> bool:
    """True when the summary names the version and calls it a release.

    A raw substring check cannot tell "2.1.0" from "12.1.0" — the version
    must not sit inside a longer version string. And the summary must say
    "release", so a planning Feature that merely carries the fixVersion
    ("RHDH 1.10.0 Planning") cannot win the tier-2 pick.
    """
    if not re.search(rf"(?<![\d.]){re.escape(version)}(?![\d.])", summary):
        return False
    return "release" in summary.lower()


def pick_release_issue(issues: list[dict[str, Any]], version: str) -> dict[str, Any] | None:
    """Pick the release Feature for a version from fuzzy-search candidates.

    Acceptance is tiered. An exactly conventional summary wins, unless the
    issue's fixVersions contradict it (a clone with a stale fixVersion). A
    candidate with no fixVersions at all still counts on its title.
    Otherwise a candidate whose fixVersions carry the exact version and
    whose summary names the version as a whole token and calls it a release
    still counts — the fixVersion field is structured data, so it survives
    variant titles that text matching cannot. Among several qualifying
    candidates the first in Jira's created DESC order wins. Returns None
    when no candidate qualifies — never a best-effort fallback, because
    dates from the wrong release Feature are written into fix versions as
    if they were real.
    """
    expected = release_feature_summary(version).strip()
    for issue in issues:
        # Strip tolerates stray whitespace around an otherwise exact title;
        # the content itself must match exactly. A null summary counts as
        # no summary.
        fields = issue.get("fields", {})
        summary = fields.get("summary") or ""
        fix_versions = [v.get("name") for v in (fields.get("fixVersions") or [])]
        if summary.strip() != expected:
            continue
        if fix_versions and version not in fix_versions:
            continue
        return issue
    for issue in issues:
        fields = issue.get("fields", {})
        summary = fields.get("summary") or ""
        fix_versions = [v.get("name") for v in (fields.get("fixVersions") or [])]
        if version in fix_versions and _summary_names_version(summary, version):
            return issue
    return None


def release_feature_status_fields(issue: dict[str, Any]) -> dict[str, str]:
    status = issue.get("fields", {}).get("status") or {}
    status_name = status.get("name", "")
    status_category = (status.get("statusCategory") or {}).get("key", "")
    return {"status": status_name, "status_category": status_category}


def release_feature_is_closed(feature: dict[str, Any] | None) -> bool:
    if not feature:
        return False
    category = (feature.get("status_category") or "").lower()
    if category == "done":
        return True
    return (feature.get("status") or "").lower() == "closed"


def lookup_release_feature(client: Any, version: str) -> dict[str, Any] | None:
    """Return the RHDHPLAN release Feature issue for a version, including status.

    Bare stream names ("2.1") address the stream release ("2.1.0").
    """
    version = expand_stream_name(version)
    issues = client.search_issues(
        release_feature_jql(version),
        max_results=20,
        fields="summary,description,status,fixVersions",
    )
    issue = pick_release_issue(issues, version)
    if issue is None:
        return None
    key = issue.get("key", "")
    summary = issue.get("fields", {}).get("summary") or ""
    status_fields = release_feature_status_fields(issue)
    return {
        "found": True,
        "issue_key": key,
        "issue_url": f"{JIRA_BROWSE_BASE}/{key}",
        "summary": summary,
        "status": status_fields["status"],
        "status_category": status_fields["status_category"],
        "is_closed": release_feature_is_closed(status_fields),
    }


def lookup_release_doc(client: Any, version: str) -> dict[str, Any] | None:
    """Return release Feature milestones when a matching RHDHPLAN issue exists.

    Bare stream names ("2.1") address the stream release ("2.1.0").
    """
    version = expand_stream_name(version)
    issues = client.search_issues(
        release_feature_jql(version),
        max_results=20,
        fields="summary,description,status,fixVersions",
    )
    issue = pick_release_issue(issues, version)
    if issue is None:
        return None
    key = issue.get("key", "")
    summary = issue.get("fields", {}).get("summary") or ""
    description = issue.get("fields", {}).get("description")
    if not isinstance(description, dict):
        detail = client.get_issue(key, fields="description,status")
        description = detail.get("fields", {}).get("description")
        status_fields = release_feature_status_fields(detail)
    else:
        status_fields = release_feature_status_fields(issue)
    milestones = extract_milestone_dates(description)
    has_date = any(value != "TBD" for value in milestones.values())
    base = {
        "issue_key": key,
        "issue_url": f"{JIRA_BROWSE_BASE}/{key}",
        "summary": summary,
        "status": status_fields["status"],
        "status_category": status_fields["status_category"],
        "is_closed": release_feature_is_closed(status_fields),
        "milestones": milestones,
        "has_usable_dates": has_date,
    }
    return base
