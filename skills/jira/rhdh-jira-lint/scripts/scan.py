#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""Scan RHDH Jira for lint findings and propose the standard remediation.

Read-only. This is the deterministic half of the hygiene sweep: it applies the
same rules as the RHDH Jira lint job and emits one JSON finding per violation,
each carrying the action class the remediation SOP assigns to it and the person
to mention in the receipt comment.

Usage:
  uv run scripts/scan.py --assignee me
  uv run scripts/scan.py --team "RHDH Install"
  uv run scripts/scan.py --release 1.10.0
  uv run scripts/scan.py --keys RHIDP-1234,RHIDP-1235 --md
  uv run scripts/scan.py --jql "project = RHIDP AND sprint in openSprints()"

Exit codes: 0 findings or none; 2 usage; 3 no credentials; 4 Jira request failed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _scan_helpers import (  # noqa: E402
    EXCLUDED_STATUSES,
    PROJECTS,
    RN_NOT_REQUIRED,
    SEARCH_BOUND,
    SEARCH_FIELDS,
    WAIVER_LABEL,
    ScanError,
    _names,
    acceptance_criteria_count,
    active_versions,
    description_text,
    discover_calendar,
    has_value,
    is_docs_team,
    is_release_component,
    load_email_token,
    load_release_calendar,
    load_snapshot,
    mention_for,
    release_phase,
    resolve_fields,
    resolve_fields_from_raw,
    search_issues,
    team_names,
    text_nonempty,
)

# --------------------------------------------------------------------------- #
# Rule evaluation
# --------------------------------------------------------------------------- #


def _finding(
    issue: dict[str, Any],
    rule: str,
    *,
    field: str,
    action: str,
    severity: str,
    detail: str,
    evidence: dict[str, Any] | None = None,
    proposed: dict[str, Any] | None = None,
) -> dict[str, Any]:
    fields = issue.get("fields") or {}
    key = issue.get("key")
    return {
        "rule": rule,
        "key": key,
        "url": f"https://redhat.atlassian.net/browse/{key}",
        "project": (fields.get("project") or {}).get("key"),
        "type": (fields.get("issuetype") or {}).get("name"),
        "status": (fields.get("status") or {}).get("name"),
        "assignee": (fields.get("assignee") or {}).get("emailAddress"),
        "reporter": (fields.get("reporter") or {}).get("emailAddress"),
        "mention": mention_for(fields),
        "summary": fields.get("summary"),
        "labels": fields.get("labels") or [],
        "updated": fields.get("updated"),
        "field": field,
        "action": action,
        "severity": severity,
        "detail": detail,
        "evidence": evidence or {},
        "proposed": proposed,
    }


def excluded(issue: dict[str, Any]) -> bool:
    fields = issue.get("fields") or {}
    issue_type = fields.get("issuetype") or {}
    status = (fields.get("status") or {}).get("name")
    summary = str(fields.get("summary") or "").lower()
    return bool(
        issue_type.get("subtask")
        or status in EXCLUDED_STATUSES
        or issue_type.get("name") == "Outcome"
        or "[test execution]" in summary
    )


def waiver_for(labels: Any) -> tuple[bool, str | None]:
    """Return (waived, expiry) for the hygiene-waived label family.

    `hygiene-waived` never expires; it wins over any month-bound label, so an
    old `hygiene-waived-YYYY-MM` left beside it cannot resurrect the finding.
    `hygiene-waived-YYYY-MM` expires at the end of that month, so a deliberate
    blank is revisited instead of nagged about.
    """
    if not isinstance(labels, list):
        return False, None
    expiry: str | None = None
    waived = False
    permanent = False
    for label in labels:
        if label == WAIVER_LABEL:
            waived = True
            permanent = True
        elif isinstance(label, str) and label.startswith(f"{WAIVER_LABEL}-"):
            suffix = label[len(WAIVER_LABEL) + 1 :]
            match = re.fullmatch(r"(\d{4})-(\d{2})", suffix)
            if not match:
                continue
            year, month = int(match.group(1)), int(match.group(2))
            if not 1 <= month <= 12:
                continue
            ends = (date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)).isoformat()
            waived = True
            expiry = ends
    if permanent:
        return True, None
    return waived, expiry


def _waiver_state(issue: dict[str, Any], today: date) -> tuple[bool, str | None, bool]:
    """Return (waived, expiry, expired)."""
    waived, expiry = waiver_for((issue.get("fields") or {}).get("labels"))
    if not waived:
        return False, None, False
    expired = bool(expiry and datetime.strptime(expiry, "%Y-%m-%d").date() < today)
    return waived, expiry, expired


def evaluate(issue: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Apply the lint rule set to one issue and return its findings."""
    if excluded(issue):
        return []

    fields = issue.get("fields") or {}
    issue_type = (fields.get("issuetype") or {}).get("name", "")
    key = issue.get("key")
    project = (fields.get("project") or {}).get("key", "")
    finders = ctx["fields"]
    calendar: dict[str, dict[str, str]] = ctx.get("calendar") or {}
    today: date = ctx["today"]
    parents: dict[str, dict[str, Any]] = ctx.get("parents") or {}
    parent_key = ((fields.get("parent") or {}) or {}).get("key")
    parent = parents.get(parent_key) if parent_key else None
    parent_fields = (parent or {}).get("fields") or {}
    docs_team = is_docs_team(fields, [finders["team"]] if "team" in finders else [])
    release_component = is_release_component(fields)
    findings: list[dict[str, Any]] = []
    text = description_text(fields)
    ac_count = acceptance_criteria_count(text)

    waiver_evidence = {"labels": fields.get("labels") or []}

    # Required on every issue type.
    if not has_value(fields.get("components")):
        parent_components = _names(parent_fields.get("components"))
        proposed = (
            {"fields": {"components": [{"name": name} for name in parent_components]}}
            if parent_components
            else None
        )
        findings.append(
            _finding(
                issue,
                "LINT-COMPONENT",
                field="Component/s",
                action="derive" if proposed else "choose",
                severity="error",
                detail=(
                    f"Inherited from {parent_key}."
                    if proposed
                    else "No parent component to inherit; needs an owner decision."
                ),
                evidence={
                    "current": [],
                    "parent": parent_key,
                    "parent_components": parent_components,
                    **waiver_evidence,
                },
                proposed=proposed,
            )
        )

    priority = (fields.get("priority") or {}).get("name")
    if not has_value(priority) or priority == "Undefined":
        parent_priority = (parent_fields.get("priority") or {}).get("name")
        proposed = (
            {"fields": {"priority": {"name": parent_priority}}}
            if has_value(parent_priority) and parent_priority != "Undefined"
            else None
        )
        findings.append(
            _finding(
                issue,
                "LINT-PRIORITY",
                field="Priority",
                action="derive" if proposed else "choose",
                severity="error",
                detail=(
                    f"Inherited from {parent_key}."
                    if proposed
                    else "No parent priority; Blocker and Critical are never inferred."
                ),
                evidence={
                    "current": priority or None,
                    "parent": parent_key,
                    "parent_priority": parent_priority,
                    **waiver_evidence,
                },
                proposed=proposed,
            )
        )

    size_id = finders.get("size")
    points_id = finders.get("story_points")
    if issue_type in ("Epic", "Feature"):
        if size_id and not has_value(fields.get(size_id)) and not docs_team:
            findings.append(
                _finding(
                    issue,
                    "LINT-SIZE",
                    field="Size",
                    action="estimate",
                    severity="warning",
                    detail="T-shirt size missing; estimate from the issue's own scope.",
                    evidence={
                        "current": None,
                        "acceptance_criteria": ac_count,
                        "description_chars": len(text.strip()),
                        "child_sizes": (ctx.get("children") or {}).get(key, {}),
                        **waiver_evidence,
                    },
                )
            )
    elif issue_type in ("Story", "Task", "Bug"):
        if points_id and not has_value(fields.get(points_id)) and not docs_team:
            findings.append(
                _finding(
                    issue,
                    "LINT-POINTS",
                    field="Story Points",
                    action="estimate",
                    severity="error",
                    detail="Story Points missing; estimate from scope, not from a guess.",
                    evidence={
                        "current": None,
                        "acceptance_criteria": ac_count,
                        "description_chars": len(text.strip()),
                        "is_spike": str(fields.get("summary") or "").upper().startswith("SPIKE:"),
                        **waiver_evidence,
                    },
                )
            )

    fix_versions = _names(fields.get("fixVersions"))
    if len(fix_versions) > 1:
        active = [
            version for version in fix_versions if version in active_versions(calendar, today)
        ]
        parent_versions = _names(parent_fields.get("fixVersions"))
        keep = (
            active[0]
            if len(active) == 1
            else (parent_versions[0] if len(parent_versions) == 1 else None)
        )
        proposed = {"fields": {"fixVersions": [{"name": keep}]}} if keep else None
        findings.append(
            _finding(
                issue,
                "LINT-FIXVERSION-MULTI",
                field="Fix Version/s",
                action="derive" if proposed else "choose",
                severity="error",
                detail=(
                    f"Keep {keep}; the other version is not the owner."
                    if proposed
                    else "Two or more plausible versions; the owner must pick."
                ),
                evidence={
                    "current": fix_versions,
                    "active_releases": active,
                    "parent_versions": parent_versions,
                    **waiver_evidence,
                },
                proposed=proposed,
            )
        )

    # Release-phase rules. One violation per rule even with several fix versions.
    seen: set[str] = set()
    for version in fix_versions:
        phase, boundary = release_phase(version, calendar, today)
        if phase is None or phase == "Development":
            continue
        if phase in ("Feature Freeze", "Code Freeze"):
            rule = "LINT-FF-PRIORITY" if phase == "Feature Freeze" else "LINT-CF-PRIORITY"
            allowed = ("Critical", "Blocker") if phase == "Feature Freeze" else ("Blocker",)
            if rule not in seen and not release_component and priority not in allowed:
                seen.add(rule)
                findings.append(
                    _finding(
                        issue,
                        rule,
                        field="Priority",
                        action="escalate",
                        severity="error",
                        detail=(
                            f"{phase} for {version} (since {boundary}); only "
                            f"{' or '.join(allowed)} may stay in progress."
                        ),
                        evidence={
                            "current": priority,
                            "fix_version": version,
                            "phase": phase,
                            "boundary": boundary,
                            "allowed": list(allowed),
                            "options": [
                                "move the fix version to a later release",
                                "escalate priority with the PM and Release Manager",
                                "descope from the release",
                            ],
                            **waiver_evidence,
                        },
                    )
                )
        if phase == "GA Push" and "LINT-GA-OPEN" not in seen:
            seen.add("LINT-GA-OPEN")
            findings.append(
                _finding(
                    issue,
                    "LINT-GA-OPEN",
                    field="Status",
                    action="escalate",
                    severity="error",
                    detail=f"GA has shipped for {version} (since {boundary}); the issue is still open.",
                    evidence={
                        "current": (fields.get("status") or {}).get("name"),
                        "fix_version": version,
                        "phase": phase,
                        "boundary": boundary,
                        "options": [
                            "close with the resolution that matches the outcome",
                            "move to a follow-up release if the work is real",
                        ],
                        **waiver_evidence,
                    },
                )
            )

    # Release-note rules for Features and Bugs after Feature Freeze.
    if issue_type in ("Feature", "Bug") and project in PROJECTS:
        phases = {
            phase
            for phase, _ in (release_phase(version, calendar, today) for version in fix_versions)
        }
        post_freeze = phases & {"Feature Freeze", "Code Freeze", "GA Push"}
        if post_freeze and not release_component:
            rn_type_id = finders.get("rn_type")
            rn_text_id = finders.get("rn_text")
            rn_status_id = finders.get("rn_status")
            rn_type = None
            if rn_type_id:
                raw = fields.get(rn_type_id)
                if isinstance(raw, dict):
                    rn_type = raw.get("value")
                elif raw:
                    rn_type = str(raw)
            rn_text = fields.get(rn_text_id) if rn_text_id else None
            rn_status = fields.get(rn_status_id) if rn_status_id else None
            phase_name = sorted(post_freeze)[0]
            evidence = {
                "phase": phase_name,
                "fix_versions": fix_versions,
                "rn_type": rn_type,
                "has_rn_text": text_nonempty(rn_text),
                "labels": fields.get("labels") or [],
            }

            if rn_type_id and not rn_type:
                findings.append(
                    _finding(
                        issue,
                        "LINT-RN-TYPE",
                        field="Release Note Type",
                        action="classify",
                        severity="warning",
                        detail=f"Required after {phase_name}; classify from the change itself.",
                        evidence=evidence,
                    )
                )
            if rn_text_id and rn_type != RN_NOT_REQUIRED and not text_nonempty(rn_text):
                findings.append(
                    _finding(
                        issue,
                        "LINT-RN-TEXT",
                        field="Release Note Text",
                        action="draft",
                        severity="warning",
                        detail="Release note text missing; draft it from the summary and outcome.",
                        evidence=evidence,
                    )
                )
            if rn_status_id and rn_type and rn_type != RN_NOT_REQUIRED and not has_value(rn_status):
                findings.append(
                    _finding(
                        issue,
                        "LINT-RN-STATUS",
                        field="Release Note Status",
                        action="derive",
                        severity="warning",
                        detail="Release Note Status must be Proposed once the note is written.",
                        evidence=evidence,
                        proposed={"fields": {rn_status_id: {"value": "Proposed"}}},
                    )
                )

    waived, expiry, expired = _waiver_state(issue, today)
    for finding in findings:
        finding["waived"] = waived and not expired
        finding["waiver_expires"] = expiry
        if waived and expired:
            finding["action"] = "review-waiver"
            finding["detail"] = (
                f"Waiver expired on {expiry}; re-decide or renew it. {finding['detail']}"
            )
    return findings


# --------------------------------------------------------------------------- #
# Collection
# --------------------------------------------------------------------------- #


def _children_index(issues: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Summarise sized children per parent, for Epic/Feature estimation."""
    index: dict[str, dict[str, Any]] = {}
    for issue in issues:
        fields = issue.get("fields") or {}
        parent_key = ((fields.get("parent") or {}) or {}).get("key")
        if not parent_key:
            continue
        bucket = index.setdefault(parent_key, {"count": 0, "sized": 0, "points": 0.0, "sizes": []})
        bucket["count"] += 1
        points = fields.get("story_points_value")
        size = fields.get("size_value")
        if isinstance(points, (int, float)) and points:
            bucket["sized"] += 1
            bucket["points"] += float(points)
        if size:
            bucket["sized"] += 1
            bucket["sizes"].append(size)
    return index


def _attach_values(issues: list[dict[str, Any]], finders: dict[str, str]) -> None:
    """Copy the resolved custom fields onto simple keys for evidence building."""
    for issue in issues:
        fields = issue.get("fields") or {}
        if size_id := finders.get("size"):
            raw = fields.get(size_id)
            fields["size_value"] = raw.get("value") if isinstance(raw, dict) else raw
        if points_id := finders.get("story_points"):
            fields["story_points_value"] = fields.get(points_id)


def build_jql(args: argparse.Namespace) -> str:
    if args.keys:
        keys = [key.strip() for key in args.keys.split(",") if key.strip()]
        return f"key in ({','.join(keys)})"
    if args.jql:
        return args.jql
    clauses = [f"project in ({','.join(PROJECTS)})", "status != Closed", SEARCH_BOUND]
    if args.assignee:
        assignee = "currentUser()" if args.assignee == "me" else f'"{args.assignee}"'
        clauses.insert(1, f"assignee = {assignee}")
    if args.release:
        clauses.append(f'fixVersion = "{args.release}"')
    return " AND ".join(clauses)


def scan_digest(
    jql: str, fields: dict[str, str], findings: list[dict[str, Any]], waived: list[dict[str, Any]]
) -> str:
    """Digest over everything the remediation plan may be built from.

    The executor recomputes this from the saved scan report, so the dumps
    options are part of the contract: sort_keys, tight separators, default
    ensure_ascii.
    """
    material = {"scope": jql, "fields": fields, "findings": findings, "waived": waived}
    return hashlib.sha256(
        json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


BATCH_TIERS = {"escalate": 0, "derive": 1}
SEVERITY_RANK = {"error": 0, "warning": 1}


def select_batch(findings: list[dict[str, Any]], size: int) -> list[str]:
    """Pick the next `size` issues to lint, in the documented priority order.

    Mirrors the rhdh-bug-triage batch rules: release commitments first, then
    the mechanical parent-inheritance writes, then everything else; within a
    tier the stalest issue first, error severity before warning, ties by key.
    The scan reports every finding; the batch bounds what one run may plan.
    """
    issues: dict[str, dict[str, Any]] = {}
    for finding in findings:
        entry = issues.setdefault(
            finding["key"],
            {
                "tier": 9,
                "severity": 9,
                "updated": finding.get("updated") or "",
                "key": finding["key"],
            },
        )
        entry["tier"] = min(entry["tier"], BATCH_TIERS.get(finding.get("action"), 9))
        entry["severity"] = min(entry["severity"], SEVERITY_RANK.get(finding.get("severity"), 9))
        updated = finding.get("updated")
        if updated and (not entry["updated"] or updated < entry["updated"]):
            entry["updated"] = updated
    ranked = sorted(
        issues.values(),
        key=lambda entry: (entry["tier"], entry["severity"], entry["updated"], entry["key"]),
    )
    return [entry["key"] for entry in ranked[: max(1, size)]]


def collect(args: argparse.Namespace) -> dict[str, Any]:
    warnings: list[str] = []
    snapshot: dict[str, Any] | None = None
    if getattr(args, "snapshot", None):
        # The host fetched this through its own authorized integration; the
        # scanner needs no credentials and never contacts Jira.
        snapshot = load_snapshot(args.snapshot)
        finders, missing = resolve_fields_from_raw(snapshot["fields"])
        jql = snapshot["jql"]
        issues = list(snapshot["issues"])
        truncated = len(snapshot["issues"]) > args.limit
        if truncated:
            issues = issues[: args.limit]
    else:
        credential = load_email_token()
        finders, missing = resolve_fields(credential)
        search_fields = list(dict.fromkeys([*SEARCH_FIELDS, *finders.values()]))
        jql = build_jql(args)
        issues, truncated = search_issues(
            credential, jql, search_fields, page_size=args.page_size, limit=args.limit
        )
    if truncated:
        warnings.append(
            f"stopped at the {args.limit}-issue limit; narrow the scope for a full sweep"
        )
    if missing:
        warnings.append(
            "fields not found by name, their rules are skipped: " + ", ".join(sorted(missing))
        )
    if "team" in missing:
        warnings.append(
            "Team field not found; the RHIDP - Documentation exemption did not run, "
            "so sizing findings may be false positives"
        )

    if args.team:
        wanted = args.team.strip().lower()
        team_id = finders.get("team")
        if not team_id:
            warnings.append("--team ignored: the Team field could not be resolved")
        else:
            issues = [
                issue
                for issue in issues
                if any(
                    name.lower() == wanted
                    for name in team_names(issue.get("fields") or {}, [team_id])
                )
            ]

    _attach_values(issues, finders)

    parent_keys = sorted(
        {
            ((issue.get("fields") or {}).get("parent") or {}).get("key")
            for issue in issues
            if ((issue.get("fields") or {}).get("parent") or {}).get("key")
        }
    )
    parents: dict[str, dict[str, Any]] = {}
    if snapshot is not None:
        index = {str(item.get("key")): item for item in snapshot["issues"]}
        parents = {key: index[key] for key in parent_keys if key in index}
        missing_parents = [key for key in parent_keys if key not in index]
        if missing_parents:
            warnings.append(
                f"{len(missing_parents)} parent issue(s) missing from the snapshot; "
                "component and priority inheritance degraded for: " + ", ".join(missing_parents)
            )
    elif parent_keys:
        parent_fields = list(
            dict.fromkeys(
                [
                    "summary",
                    "status",
                    "issuetype",
                    "priority",
                    "components",
                    "fixVersions",
                    *finders.values(),
                ]
            )
        )
        fetched, _ = search_issues(
            credential,
            f"key in ({','.join(parent_keys)})",
            parent_fields,
            page_size=args.page_size,
            limit=len(parent_keys),
        )
        parents = {issue.get("key"): issue for issue in fetched}

    calendar_path = discover_calendar(args.release_calendar)
    calendar: dict[str, dict[str, str]] = {}
    calendar_problems: list[dict[str, Any]] = []
    if calendar_path:
        try:
            calendar, calendar_problems = load_release_calendar(calendar_path)
        except (OSError, ScanError) as exc:
            warnings.append(f"release calendar could not be read: {exc}")
        if not calendar and not calendar_problems:
            warnings.append(
                f"release calendar {calendar_path} yielded no usable entries; "
                "check its format — freeze and release-note rules did not run"
            )
    for problem in calendar_problems:
        warnings.append(
            f"{problem['version']}: calendar entry {problem['reason']} "
            f"({', '.join(problem['missing'])}); rules needing it did not run"
        )
    if not calendar_path or not calendar:
        warnings.append(
            "no usable release calendar; freeze and release-note rules did not run "
            "(pass the dates from /rhdh-release-schedule with --release-calendar)"
        )

    scoped_fix_versions = sorted(
        {
            version
            for issue in issues
            for version in _names((issue.get("fields") or {}).get("fixVersions"))
        }
    )
    calendar_missing_versions = [
        version for version in scoped_fix_versions if version not in calendar
    ]
    if calendar_missing_versions:
        shown = ", ".join(calendar_missing_versions[:10])
        suffix = "" if len(calendar_missing_versions) <= 10 else ", ..."
        warnings.append(
            f"{len(calendar_missing_versions)} fix version(s) in scope have no usable calendar "
            f"entry: {shown}{suffix}"
        )

    if args.today:
        try:
            today = datetime.strptime(args.today, "%Y-%m-%d").date()
        except ValueError as exc:
            raise ScanError("--today must be YYYY-MM-DD", code=2) from exc
    else:
        today = date.today()
    ctx = {
        "fields": finders,
        "calendar": calendar,
        "today": today,
        "parents": parents,
        "children": _children_index(issues),
    }

    findings: list[dict[str, Any]] = []
    waived: list[dict[str, Any]] = []
    for issue in issues:
        for finding in evaluate(issue, ctx):
            if finding["waived"] and not args.include_waived:
                waived.append(finding)
            else:
                findings.append(finding)

    summary: dict[str, int] = {}
    by_action: dict[str, int] = {}
    for finding in findings:
        summary[finding["rule"]] = summary.get(finding["rule"], 0) + 1
        by_action[finding["action"]] = by_action.get(finding["action"], 0) + 1

    digest_value = scan_digest(jql, finders, findings, waived)
    batch = select_batch(findings, args.batch_size)

    return {
        "schema": 1,
        "generated": datetime.now().isoformat(timespec="seconds"),
        "scan_digest": digest_value,
        "scope": {
            "jql": jql,
            "issues_scanned": len(issues),
            "truncated": truncated,
            "batch": batch,
            "batch_size": max(1, args.batch_size),
            "calendar": bool(calendar),
            "calendar_source": calendar_path,
            "calendar_problems": calendar_problems,
            "calendar_missing_versions": calendar_missing_versions,
            "today": today.isoformat(),
            **(
                {"snapshot": {"path": args.snapshot, "generated": snapshot.get("generated")}}
                if snapshot is not None
                else {}
            ),
        },
        "fields": finders,
        "warnings": warnings,
        "summary": {"by_rule": summary, "by_action": by_action, "findings": len(findings)},
        "findings": findings,
        "waived": waived,
    }


def render_markdown(report: dict[str, Any]) -> str:
    scope = report["scope"]
    lines = [
        "## Jira lint",
        "",
        f"Scanned {scope['issues_scanned']} issues | "
        f"{report['summary']['findings']} findings | "
        f"{len(report['waived'])} waived",
        "",
        f"`{scope['jql']}`",
        "",
    ]
    for warning in report["warnings"]:
        lines.append(f"> {warning}")
    if report["warnings"]:
        lines.append("")
    batch = scope.get("batch") or []
    if batch:
        lines.append(f"**Batch (next {len(batch)}):** {', '.join(batch)}")
        lines.append("")
    if not report["findings"]:
        lines.append("No findings.")
        return "\n".join(lines)

    lines += [
        "| Issue | Rule | Field | Action | Detail |",
        "|-------|------|-------|--------|--------|",
    ]
    for finding in report["findings"]:
        detail = finding["detail"].replace("|", "\\|")
        lines.append(
            f"| [{finding['key']}]({finding['url']}) | {finding['rule']} | "
            f"{finding['field']} | {finding['action']} | {detail} |"
        )
    return "\n".join(lines)


def emit_query(args: argparse.Namespace) -> int:
    """Print the fetch spec for the host's authorized integration.

    The host (an agent with an authenticated Jira integration, or a runner
    like chai-bot) runs this query, writes the result as a snapshot, and the
    scanner works offline from the file. The snapshot contract is in
    references/snapshot.md.
    """
    spec = {
        "jql": build_jql(args),
        "search": {
            "fields": ["*all"],
            "note": "aggregate every page into snapshot.issues",
        },
        "field_metadata": "GET /rest/api/3/field — include the raw response as snapshot.fields",
        "contract": "references/snapshot.md",
    }
    json.dump(spec, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan RHDH Jira for lint findings.")
    parser.add_argument("--jql", help="Explicit JQL. Overrides the default scope.")
    parser.add_argument("--keys", help="Comma-separated issue keys.")
    parser.add_argument("--assignee", help="Email, or 'me' for the current user.")
    parser.add_argument("--team", help="Filter client-side by Jira team name.")
    parser.add_argument("--release", help="Restrict to one fix version.")
    parser.add_argument(
        "--release-calendar",
        help="Calendar file from /rhdh-release-schedule (YAML or JSON). The sweep writes it; no default is read.",
    )
    parser.add_argument(
        "--snapshot",
        help="Host-prepared snapshot JSON (see references/snapshot.md). No Jira credentials needed.",
    )
    parser.add_argument(
        "--emit-query",
        action="store_true",
        help="Print the fetch spec for the host's authorized integration and exit.",
    )
    parser.add_argument("--today", help="YYYY-MM-DD override for release-phase tests.")
    parser.add_argument("--limit", type=int, default=500, help="Maximum issues to scan.")
    parser.add_argument("--page-size", type=int, default=100)
    parser.add_argument(
        "--batch-size",
        type=int,
        default=5,
        help="Issues one run may plan, selected by priority order (default 5).",
    )
    parser.add_argument("--include-waived", action="store_true", help="Report active waivers too.")
    parser.add_argument(
        "--md", action="store_true", help="Render a Markdown table instead of JSON."
    )
    args = parser.parse_args(argv)

    if args.emit_query:
        return emit_query(args)

    try:
        report = collect(args)
    except ScanError as exc:
        json.dump({"ok": False, "error": str(exc), "status": exc.status}, sys.stdout)
        sys.stdout.write("\n")
        return exc.code

    if args.md:
        print(render_markdown(report))
    else:
        json.dump(report, sys.stdout, indent=2)
        sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
