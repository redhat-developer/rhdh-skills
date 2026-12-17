#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""Apply a hardened Jira lint remediation plan.

The plan is schema 2. It carries the scanner result, the evidence behind every
decision, and the exact field writes that are authorized. Comments are derived
from successful writes; they are never supplied as a separate free-form list.

Dry-run is the default. Nothing is written to Jira unless --confirm is passed,
and a confirmed run additionally requires the scan report, a durable receipt
path, and a revert-plan path. The plan is untrusted input: the executor
re-resolves the custom-field mapping against live Jira, verifies the scan
report's digest, and checks that every planned mutation corresponds to an
actual scanner finding before any write.

Usage:
  uv run scripts/apply.py --plan /tmp/lint-plan.json --scan-report /tmp/lint-scan.json
  uv run scripts/apply.py --plan /tmp/lint-plan.json --scan-report /tmp/lint-scan.json \
      --confirm --receipt /tmp/lint-receipt.json --revert-plan /tmp/lint-revert.json

Token discovery: JIRA_TOKEN_FILE, else `.jira-token` next to acli. The Jira host
is fixed to the Red Hat instance; arbitrary base URLs are not accepted.

Exit codes: 0 run finished; 1 run stopped on a failure; 2 validation or setup;
3 no credentials; 4 Jira request failed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

# Shared adapter and the scanner's field-name aliases live in sibling skills
# (requiresSkills dependencies).
_jira_api_scripts = Path(__file__).resolve().parents[3] / "reference" / "rhdh-jira-api" / "scripts"
if str(_jira_api_scripts) not in sys.path:
    sys.path.insert(0, str(_jira_api_scripts))

try:
    from jira_rest import (  # noqa: E402
        JIRA_HOST,
        JiraClientError,
        resolve_custom_fields,
    )
    from jira_rest import (
        load_email_token as load_jira_email_token,
    )
    from jira_rest import (
        request_with_retry as jira_request_with_retry,
    )
except ImportError as exc:  # pragma: no cover - exercised only on broken installs
    raise SystemExit(
        "the shared Jira REST adapter (rhdh-jira-api scripts/jira_rest.py) is "
        "missing; rhdh-jira-lint requires the rhdh-jira-api skill"
    ) from exc

import scan as scan_mod  # noqa: E402
from _scan_helpers import (  # noqa: E402
    FIELD_NAMES,  # noqa: E402
    ScanError,
    load_snapshot,
    resolve_fields_from_raw,
)

COMMENT_MARKER = "rhdh-jira-lint"
ATTRIBUTION = f"{COMMENT_MARKER} · AI-generated. Check for accuracy."
COMMENT_VISIBILITY = {"type": "group", "value": "Red Hat Employee"}
PROJECTS = ("RHIDP", "RHDHPLAN", "RHDHBUGS")
EXCLUDED_STATUSES = ("Closed", "Release Pending")
EXCLUDED_TYPES = ("Outcome",)
PRIORITIES_DIRECT = {"Normal", "Major", "Minor"}
PRIORITIES_INHERITED = {"Blocker", "Critical"}
POINTS = {1, 2, 3, 5, 8}
SIZES = {"XS", "S", "M", "L", "XL"}
UNDEFINED_PRIORITY = "Undefined"
RULES = {
    "LINT-COMPONENT",
    "LINT-PRIORITY",
    "LINT-POINTS",
    "LINT-SIZE",
    "LINT-FIXVERSION-MULTI",
    "LINT-FF-PRIORITY",
    "LINT-CF-PRIORITY",
    "LINT-GA-OPEN",
    "LINT-RN-TYPE",
    "LINT-RN-TEXT",
    "LINT-RN-STATUS",
}
WRITE_RULES = {
    "LINT-COMPONENT": "components",
    "LINT-PRIORITY": "priority",
    "LINT-POINTS": "story_points",
    "LINT-SIZE": "size",
    "LINT-FIXVERSION-MULTI": "fixVersions",
    "LINT-RN-TYPE": "rn_type",
    "LINT-RN-TEXT": "rn_text",
    "LINT-RN-STATUS": "rn_status",
}
DECISIONS = {"supported", "insufficient", "human_required", "waived"}
ACTIONS = {
    "derive",
    "estimate",
    "classify",
    "draft",
    "escalate",
    "choose",
    "review-waiver",
}
PLAN_KEYS = {"schema", "run_id", "scan_digest", "scope", "fields", "issues", "revert"}
ISSUE_KEYS = {
    "key",
    "summary",
    "project",
    "issuetype",
    "status",
    "labels",
    "expected_updated",
    "mention",
    "findings",
}
FINDING_KEYS = {
    "rule",
    "action",
    "decision",
    "evidence",
    "set",
    "precondition",
    "reason",
}


class ApplyError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, code: int = 4):
        super().__init__(message)
        self.status = status
        self.code = code


class FatalRunError(RuntimeError):
    pass


def load_email_token() -> str:
    try:
        return load_jira_email_token()
    except JiraClientError as exc:
        raise ApplyError(str(exc), code=3) from exc


def request_with_retry(
    path: str,
    credential: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
) -> Any:
    try:
        return jira_request_with_retry(path, credential, method=method, body=body)
    except JiraClientError as exc:
        raise ApplyError(str(exc), status=exc.status) from exc


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def plan_hash(plan: dict[str, Any]) -> str:
    return digest(plan)


def _text(node: Any) -> str:
    if isinstance(node, list):
        return " ".join(_text(item) for item in node)
    if not isinstance(node, dict):
        return str(node) if node is not None else ""
    if node.get("type") == "text":
        return str(node.get("text") or "")
    if node.get("type") == "mention":
        return str((node.get("attrs") or {}).get("text") or "")
    return " ".join(_text(child) for child in node.get("content") or [])


def is_adf(value: Any) -> bool:
    return isinstance(value, dict) and value.get("type") == "doc"


def adf_nonempty(value: Any) -> bool:
    return is_adf(value) and bool(_text(value).strip())


def normalize(value: Any) -> Any:
    if isinstance(value, dict):
        if "value" in value:
            return normalize(value["value"])
        if "name" in value:
            return value["name"]
        if is_adf(value):
            return " ".join(_text(value).split())
        return {key: normalize(item) for key, item in value.items()}
    if isinstance(value, list):
        return sorted(str(normalize(item)) for item in value)
    return value


def values_match(expected: Any, actual: Any) -> bool:
    if is_adf(expected):
        return " ".join(_text(expected).split()) == " ".join(_text(actual).split())
    return normalize(expected) == normalize(actual)


def has_value(raw: Any) -> bool:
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
    if isinstance(raw, list):
        return any(has_value(item) for item in raw)
    return bool(str(raw).strip())


def _issue_key(key: Any) -> bool:
    return isinstance(key, str) and bool(re.fullmatch(r"[A-Z][A-Z0-9]+-\d+", key))


def _nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _require_keys(obj: dict[str, Any], allowed: set[str], label: str) -> None:
    unknown = set(obj) - allowed
    if unknown:
        raise ApplyError(f"{label}: unknown keys {sorted(unknown)}", code=2)


def _validate_evidence(rule: str, evidence: Any, decision: str) -> None:
    if not isinstance(evidence, dict) or not evidence:
        raise ApplyError(f"{rule}: evidence must be a non-empty object", code=2)
    if not _nonempty_str(evidence.get("basis")):
        raise ApplyError(f"{rule}: evidence.basis must be a non-empty string", code=2)
    if decision != "supported":
        return
    if rule == "LINT-POINTS":
        if not isinstance(evidence.get("acceptance_criteria"), int):
            raise ApplyError("LINT-POINTS: evidence.acceptance_criteria must be an integer", code=2)
        if not isinstance(evidence.get("affected_areas"), list) or not evidence["affected_areas"]:
            raise ApplyError(
                "LINT-POINTS: evidence.affected_areas must be a non-empty list", code=2
            )
    if rule == "LINT-SIZE":
        if not isinstance(evidence.get("scope_signals"), list) or not evidence["scope_signals"]:
            raise ApplyError("LINT-SIZE: evidence.scope_signals must be a non-empty list", code=2)
    if rule == "LINT-FIXVERSION-MULTI":
        if not _nonempty_str(evidence.get("chosen_version")):
            raise ApplyError("LINT-FIXVERSION-MULTI: evidence.chosen_version is required", code=2)
        if not isinstance(evidence.get("current_versions"), list):
            raise ApplyError(
                "LINT-FIXVERSION-MULTI: evidence.current_versions must be a list", code=2
            )
    if rule == "LINT-RN-TYPE":
        if not _nonempty_str(evidence.get("component")):
            raise ApplyError("LINT-RN-TYPE: evidence.component is required", code=2)
    if rule == "LINT-RN-TEXT":
        if not _nonempty_str(evidence.get("summary")):
            raise ApplyError("LINT-RN-TEXT: evidence.summary is required", code=2)
        if not _nonempty_str(evidence.get("outcome")):
            raise ApplyError("LINT-RN-TEXT: evidence.outcome is required", code=2)
    if rule == "LINT-RN-STATUS":
        if not _nonempty_str(evidence.get("rn_type")):
            raise ApplyError("LINT-RN-STATUS: evidence.rn_type is required", code=2)


def _validate_value(
    rule: str,
    field: str,
    value: Any,
    evidence: dict[str, Any],
    *,
    revert: bool = False,
) -> None:
    if rule == "LINT-COMPONENT":
        if not isinstance(value, list) or (not value and not revert):
            raise ApplyError("LINT-COMPONENT: components must be a non-empty list", code=2)
        names = [item.get("name") if isinstance(item, dict) else None for item in value]
        if any(not _nonempty_str(name) for name in names):
            raise ApplyError("LINT-COMPONENT: every component needs a name", code=2)
        if len(set(names)) != len(names):
            raise ApplyError("LINT-COMPONENT: duplicate component names are not allowed", code=2)
    elif rule == "LINT-PRIORITY":
        if value is None and revert:
            return
        if not isinstance(value, dict) or not _nonempty_str(value.get("name")):
            raise ApplyError("LINT-PRIORITY: priority must be {name: ...}", code=2)
        priority = value["name"]
        if priority in PRIORITIES_DIRECT:
            return
        if priority in PRIORITIES_INHERITED:
            if evidence.get("parent_priority") != priority or not _issue_key(
                evidence.get("parent")
            ):
                raise ApplyError(
                    f"LINT-PRIORITY: {priority} is only allowed when inherited from a parent",
                    code=2,
                )
            return
        raise ApplyError(f"LINT-PRIORITY: unsupported priority {priority!r}", code=2)
    elif rule == "LINT-POINTS":
        if value is None and revert:
            return
        if not isinstance(value, int) or isinstance(value, bool) or value not in POINTS:
            raise ApplyError("LINT-POINTS: story points must be 1, 2, 3, 5, or 8", code=2)
    elif rule == "LINT-SIZE":
        if value is None and revert:
            return
        if not isinstance(value, str) or value not in SIZES:
            raise ApplyError("LINT-SIZE: size must be XS, S, M, L, or XL", code=2)
    elif rule == "LINT-FIXVERSION-MULTI":
        if revert:
            names = [item.get("name") for item in value if isinstance(item, dict)]
            if (
                not isinstance(value, list)
                or len(names) != len(value)
                or sorted(str(name) for name in names)
                != sorted(str(name) for name in evidence.get("current_versions", []))
            ):
                raise ApplyError(
                    "LINT-FIXVERSION-MULTI: revert must restore the recorded current_versions",
                    code=2,
                )
            return
        if not isinstance(value, list) or len(value) != 1:
            raise ApplyError("LINT-FIXVERSION-MULTI: exactly one fix version is allowed", code=2)
        item = value[0]
        if not isinstance(item, dict) or not _nonempty_str(item.get("name")):
            raise ApplyError("LINT-FIXVERSION-MULTI: fix version needs a name", code=2)
        if item["name"] != evidence.get("chosen_version") or item["name"] not in evidence.get(
            "current_versions", []
        ):
            raise ApplyError(
                "LINT-FIXVERSION-MULTI: value does not match the recorded evidence", code=2
            )
    elif rule == "LINT-RN-TYPE":
        if value is None and revert:
            return
        if not isinstance(value, dict) or not _nonempty_str(value.get("value")):
            raise ApplyError("LINT-RN-TYPE: release note type must be {value: ...}", code=2)
    elif rule == "LINT-RN-TEXT":
        if value is None and revert:
            return
        if not adf_nonempty(value):
            raise ApplyError(
                "LINT-RN-TEXT: release note text must be a non-empty ADF document", code=2
            )
    elif rule == "LINT-RN-STATUS":
        if value is None and revert:
            return
        if not isinstance(value, dict) or value.get("value") != "Proposed":
            raise ApplyError("LINT-RN-STATUS: only Proposed is allowed", code=2)
    else:
        raise ApplyError(f"{rule}: rule does not support writes", code=2)


def validate_plan(plan: dict[str, Any]) -> tuple[list[dict[str, Any]], int, int]:
    if not isinstance(plan, dict):
        raise ApplyError("plan must be an object", code=2)
    _require_keys(plan, PLAN_KEYS, "plan")
    if plan.get("schema") != 2:
        raise ApplyError("plan.schema must be 2", code=2)
    revert_flag = plan.get("revert", False)
    if not isinstance(revert_flag, bool):
        raise ApplyError("plan.revert must be a boolean", code=2)
    plan_revert = revert_flag
    if not _nonempty_str(plan.get("run_id")):
        raise ApplyError("plan.run_id is required", code=2)
    if not isinstance(plan.get("scan_digest"), str) or not re.fullmatch(
        r"[0-9a-f]{64}", plan["scan_digest"]
    ):
        raise ApplyError("plan.scan_digest must be a sha256 hex digest", code=2)
    scope = plan.get("scope")
    if not isinstance(scope, dict):
        raise ApplyError("plan.scope must be an object", code=2)
    if not (_nonempty_str(scope.get("jql")) or isinstance(scope.get("issue_keys"), list)):
        raise ApplyError("plan.scope needs jql or issue_keys", code=2)
    fields = plan.get("fields")
    if not isinstance(fields, dict):
        raise ApplyError("plan.fields must be an object", code=2)
    issues = plan.get("issues")
    if not isinstance(issues, list) or not issues:
        raise ApplyError("plan.issues must be a non-empty list", code=2)
    scope_issue_keys = scope.get("issue_keys")
    if scope_issue_keys is not None and (
        not isinstance(scope_issue_keys, list)
        or any(not _issue_key(key) for key in scope_issue_keys)
    ):
        raise ApplyError("plan.scope.issue_keys must contain valid issue keys", code=2)

    seen_fields: set[tuple[str, str]] = set()
    issue_count = 0
    operation_count = 0
    for issue in issues:
        if not isinstance(issue, dict):
            raise ApplyError("each issue must be an object", code=2)
        _require_keys(issue, ISSUE_KEYS, f"issue {issue.get('key', '?')}")
        key = issue.get("key")
        if not _issue_key(key):
            raise ApplyError(f"invalid issue key {key!r}", code=2)
        if scope_issue_keys is not None and key not in scope_issue_keys:
            raise ApplyError(f"{key}: issue is outside plan.scope.issue_keys", code=2)
        if issue.get("project") not in PROJECTS:
            raise ApplyError(f"{key}: project is outside the allowed set", code=2)
        if issue.get("status") in EXCLUDED_STATUSES:
            raise ApplyError(f"{key}: status {issue['status']!r} is excluded", code=2)
        if issue.get("issuetype") in EXCLUDED_TYPES:
            raise ApplyError(f"{key}: issue type {issue['issuetype']!r} is excluded", code=2)
        if (
            not _nonempty_str(issue.get("summary"))
            or "[test execution]" in issue["summary"].lower()
        ):
            raise ApplyError(f"{key}: summary is missing or excluded", code=2)
        if not isinstance(issue.get("labels"), list):
            raise ApplyError(f"{key}: labels must be a list", code=2)
        if not _nonempty_str(issue.get("expected_updated")):
            raise ApplyError(f"{key}: expected_updated is required", code=2)
        mention = issue.get("mention")
        if mention is not None and not (
            isinstance(mention, dict) and _nonempty_str(mention.get("accountId"))
        ):
            raise ApplyError(f"{key}: mention must carry an accountId", code=2)
        findings = issue.get("findings")
        if not isinstance(findings, list) or not findings:
            raise ApplyError(f"{key}: findings must be a non-empty list", code=2)
        issue_count += 1
        for finding in findings:
            if not isinstance(finding, dict):
                raise ApplyError(f"{key}: each finding must be an object", code=2)
            _require_keys(finding, FINDING_KEYS, f"{key} finding")
            rule = finding.get("rule")
            if rule not in RULES:
                raise ApplyError(f"{key}: unknown rule {rule!r}", code=2)
            if finding.get("action") not in ACTIONS:
                raise ApplyError(f"{key}/{rule}: unknown action", code=2)
            decision = finding.get("decision")
            if decision not in DECISIONS:
                raise ApplyError(f"{key}/{rule}: unknown decision", code=2)
            _validate_evidence(rule, finding.get("evidence"), decision)
            if decision != "supported":
                if finding.get("set") is not None or finding.get("precondition") is not None:
                    raise ApplyError(
                        f"{key}/{rule}: non-supported findings cannot carry writes", code=2
                    )
                continue
            if rule not in WRITE_RULES:
                raise ApplyError(f"{key}/{rule}: rule does not support writes", code=2)
            logical_field = WRITE_RULES[rule]
            field = (
                logical_field
                if logical_field in {"components", "priority", "fixVersions"}
                else fields.get(logical_field)
            )
            if not _nonempty_str(field):
                raise ApplyError(f"{key}/{rule}: field {logical_field!r} is not resolved", code=2)
            if (key, field) in seen_fields:
                raise ApplyError(f"{key}/{rule}: duplicate write for field {field!r}", code=2)
            seen_fields.add((key, field))
            set_payload = finding.get("set")
            if not isinstance(set_payload, dict) or set_payload.keys() != {"fields"}:
                raise ApplyError(f"{key}/{rule}: set must be {{fields: ...}}", code=2)
            payload_fields = set_payload["fields"]
            if not isinstance(payload_fields, dict) or list(payload_fields) != [field]:
                raise ApplyError(f"{key}/{rule}: set.fields must contain exactly {field!r}", code=2)
            precondition = finding.get("precondition")
            if not isinstance(precondition, dict):
                raise ApplyError(f"{key}/{rule}: precondition is required", code=2)
            if precondition.keys() not in ({"field", "state"}, {"field", "state", "value"}):
                raise ApplyError(f"{key}/{rule}: invalid precondition keys", code=2)
            if precondition.get("field") != field:
                raise ApplyError(f"{key}/{rule}: precondition field must match the write", code=2)
            if precondition.get("state") not in {"empty", "equals"}:
                raise ApplyError(
                    f"{key}/{rule}: precondition.state must be empty or equals", code=2
                )
            if precondition.get("state") == "equals" and "value" not in precondition:
                raise ApplyError(f"{key}/{rule}: equals precondition needs a value", code=2)
            if plan_revert:
                if precondition.get("state") != "equals":
                    raise ApplyError(
                        f"{key}/{rule}: a revert restores a recorded value, "
                        "so its precondition must be equals",
                        code=2,
                    )
            elif rule == "LINT-FIXVERSION-MULTI":
                # The rule fires on a populated field: the write removes the
                # duplicate version. The authorized precondition is that the
                # field still equals the scanner-recorded set, so a newer human
                # edit is never overwritten.
                if precondition.get("state") != "equals":
                    raise ApplyError(
                        f"{key}/{rule}: precondition must be equals; the rule fires on a "
                        "populated field",
                        code=2,
                    )
                if normalize(precondition.get("value")) != normalize(
                    finding["evidence"].get("current_versions")
                ):
                    raise ApplyError(
                        f"{key}/{rule}: precondition value must be the scanner-recorded "
                        "current_versions",
                        code=2,
                    )
            elif precondition.get("state") != "empty":
                raise ApplyError(
                    f"{key}/{rule}: a remediation write may only fill an empty field; "
                    "its precondition must be empty",
                    code=2,
                )
            _validate_value(
                rule,
                field,
                payload_fields[field],
                finding["evidence"],
                revert=plan_revert,
            )
            operation_count += 1
    if issue_count > 50:
        raise ApplyError(f"plan has {issue_count} issues; the hard limit is 50", code=2)
    if operation_count > 50:
        raise ApplyError(f"plan has {operation_count} operations; the hard limit is 50", code=2)
    return issues, issue_count, operation_count


def verify_scan_report(plan: dict[str, Any], report: Any) -> None:
    """Bind the plan to the scanner's own output. Fail closed on any drift.

    The plan is agent-built; the report is the scanner's. The executor
    recomputes the report digest from its contents, requires the plan to carry
    the same digest, requires every planned finding to exist in the report,
    refuses to remediate an actively waived finding, binds derive-class values
    to the scanner's proposal, and binds each issue's expected `updated` to the
    scan. A plan that invents, edits, or ages out of its scan is refused.
    """
    if not isinstance(report, dict) or report.get("schema") != 1:
        raise ApplyError("scan report must be the scanner's schema 1 JSON output", code=2)
    findings = report.get("findings")
    waived = report.get("waived")
    fields = report.get("fields")
    jql = (report.get("scope") or {}).get("jql")
    if (
        not isinstance(findings, list)
        or not isinstance(waived, list)
        or not isinstance(fields, dict)
        or not _nonempty_str(jql)
    ):
        raise ApplyError("scan report is missing findings, waived, fields, or scope.jql", code=2)
    if scan_mod.scan_digest(jql, fields, findings, waived) != report.get("scan_digest"):
        raise ApplyError(
            "scan report digest does not match its contents; the report was edited or truncated",
            code=2,
        )
    if plan["scan_digest"] != report.get("scan_digest"):
        raise ApplyError(
            "plan.scan_digest does not match the scan report; rebuild the plan from a current scan",
            code=2,
        )

    batch = (report.get("scope") or {}).get("batch")
    if isinstance(batch, list) and batch:
        allowed = {str(key) for key in batch}
        outside = [issue["key"] for issue in plan["issues"] if issue["key"] not in allowed]
        if outside:
            raise ApplyError(
                f"plan covers issues outside the scan's batch ({', '.join(outside[:5])}"
                f"{'...' if len(outside) > 5 else ''}); the sweep lints the selected batch only",
                code=2,
            )

    report_findings: dict[tuple[str, str], dict[str, Any]] = {}
    for finding in findings:
        report_findings[(str(finding.get("key")), str(finding.get("rule")))] = finding
    waived_keys = {(str(f.get("key")), str(f.get("rule"))) for f in waived}

    for issue in plan["issues"]:
        for finding in issue["findings"]:
            handle = (issue["key"], finding["rule"])
            if handle in waived_keys and finding.get("decision") == "supported":
                raise ApplyError(
                    f"{issue['key']}/{finding['rule']}: the scanner reported this finding as "
                    "actively waived; a human exemption is not remediated",
                    code=2,
                )
            report_finding = report_findings.get(handle)
            if report_finding is None:
                raise ApplyError(
                    f"{issue['key']}/{finding['rule']}: no such finding in the scan report; "
                    "the plan may only remediate what the scanner found",
                    code=2,
                )
            if finding.get("decision") == "supported" and report_finding.get("proposed"):
                proposed_fields = (report_finding.get("proposed") or {}).get("fields") or {}
                if len(proposed_fields) == 1:
                    proposed_value = next(iter(proposed_fields.values()))
                    planned_value = finding["set"]["fields"][list(finding["set"]["fields"])[0]]
                    if normalize(proposed_value) != normalize(planned_value):
                        raise ApplyError(
                            f"{issue['key']}/{finding['rule']}: planned value diverges from "
                            "the scanner's proposed value",
                            code=2,
                        )
            updated = report_finding.get("updated")
            if _nonempty_str(updated) and issue.get("expected_updated") != updated:
                raise ApplyError(
                    f"{issue['key']}: expected_updated does not match the scan report; "
                    "the plan was not built from this scan",
                    code=2,
                )


def validate_field_mapping(
    plan: dict[str, Any], resolved: dict[str, str], missing: list[str]
) -> None:
    """Require the plan's custom-field map to match the resolved names.

    The plan's fields map is agent-built and untrusted: a wrong or hallucinated
    custom-field id would silently write to an unrelated field. The mapping is
    resolved by name by the executor itself — live, or from the snapshot's
    field metadata — and the plan must agree.
    """
    for logical, planned_id in plan["fields"].items():
        if logical not in FIELD_NAMES:
            raise ApplyError(f"plan.fields carries unknown field {logical!r}", code=2)
        if logical in missing:
            raise ApplyError(
                f"plan.fields carries {logical!r} but Jira has no field by that name; "
                "the rule cannot run",
                code=2,
            )
        if resolved.get(logical) != planned_id:
            raise ApplyError(
                f"plan.fields maps {logical!r} to {planned_id!r} but the resolved field "
                f"is {resolved.get(logical)!r}; rebuild the plan from a current scan",
                code=2,
            )


def _issue_fields(issue: dict[str, Any], fields: dict[str, str]) -> list[str]:
    result = {
        "summary",
        "status",
        "issuetype",
        "priority",
        "parent",
        "components",
        "fixVersions",
        "project",
        "labels",
        "updated",
    }
    for finding in issue["findings"]:
        if finding.get("decision") != "supported":
            continue
        rule = finding["rule"]
        logical = WRITE_RULES[rule]
        if logical not in result:
            result.add(fields.get(logical, logical))
    return sorted(result)


def read_issue(credential: str, key: str, field_ids: list[str]) -> dict[str, Any]:
    query = urllib.parse.urlencode({"fields": ",".join(dict.fromkeys(field_ids))})
    payload = request_with_retry(f"/rest/api/3/issue/{urllib.parse.quote(key)}?{query}", credential)
    return payload or {}


def write_issue(credential: str, key: str, fields: dict[str, Any]) -> None:
    request_with_retry(
        f"/rest/api/3/issue/{urllib.parse.quote(key)}?notifyUsers=false",
        credential,
        method="PUT",
        body={"fields": fields},
    )


def issue_in_scope(current: dict[str, Any], planned: dict[str, Any]) -> tuple[bool, str]:
    fields = current.get("fields") or {}
    project = (fields.get("project") or {}).get("key") or ""
    status = (fields.get("status") or {}).get("name") or ""
    issue_type = (fields.get("issuetype") or {}).get("name") or ""
    summary = fields.get("summary") or ""
    updated = fields.get("updated") or ""
    if project != planned["project"]:
        return False, f"project changed from {planned['project']} to {project or 'unknown'}"
    if status != planned["status"]:
        return False, f"status changed from {planned['status']} to {status or 'unknown'}"
    if issue_type != planned["issuetype"]:
        return False, f"issue type changed from {planned['issuetype']} to {issue_type or 'unknown'}"
    if "[test execution]" in summary.lower():
        return False, "summary is now excluded as [test execution]"
    if updated != planned["expected_updated"]:
        return False, f"issue changed since scan (updated {updated or 'unknown'})"
    return True, ""


def precondition_holds(precondition: dict[str, Any], current: Any, rule: str = "") -> bool:
    state = precondition.get("state")
    if state == "empty":
        return field_is_blank(rule, current)
    if state == "equals":
        return values_match(precondition.get("value"), current)
    raise ApplyError(f"unknown precondition state {state!r}", code=2)


def field_is_blank(rule: str, current: Any) -> bool:
    """The scanner's definition of empty, not has_value's.

    An empty ADF document is a blank release note, and a priority set to the
    literal `Undefined` option is a blank priority; the scanner flags both as
    missing, so the executor must treat both as fillable. Everything else uses
    has_value, so a value a person set is never overwritten.
    """
    if rule == "LINT-RN-TEXT" and is_adf(current):
        return not adf_nonempty(current)
    if rule == "LINT-PRIORITY":
        return current is None or normalize(current) == UNDEFINED_PRIORITY
    return not has_value(current)


def batch_id(issue: dict[str, Any], run_id: str) -> str:
    """One id per distinct batch of changes on an issue.

    Receipt metadata only: the comment body is the dedup key, so this id is
    never rendered into the comment. A batch that writes fields is scoped to
    its run; a batch with no writes (freeze escalations, expired waivers) is
    content-addressed so repeated scheduled runs report it consistently.
    """
    supported = [finding for finding in issue["findings"] if finding.get("decision") == "supported"]
    not_changed = [
        finding for finding in issue["findings"] if finding.get("decision") != "supported"
    ]
    material: dict[str, Any] = {
        "key": issue["key"],
        "supported": sorted(
            (
                {
                    "rule": finding["rule"],
                    "set": finding.get("set"),
                    "evidence": finding.get("evidence"),
                }
                for finding in supported
            ),
            key=lambda item: str(item["rule"]),
        ),
        "not_changed": sorted(
            (
                {
                    "rule": finding["rule"],
                    "decision": finding.get("decision"),
                    "reason": finding.get("reason") or (finding.get("evidence") or {}).get("basis"),
                }
                for finding in not_changed
            ),
            key=lambda item: str(item["rule"]),
        ),
    }
    if supported:
        material["run_id"] = run_id
    return digest(material)[:12]


def _paragraph(nodes: list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": "paragraph", "content": nodes}


def _text_node(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


RULE_LABELS: dict[str, str] = {
    "LINT-COMPONENT": "COMPONENTS",
    "LINT-PRIORITY": "PRIORITY",
    "LINT-POINTS": "STORY POINTS",
    "LINT-SIZE": "SIZE",
    "LINT-FIXVERSION-MULTI": "FIX VERSION",
    "LINT-RN-TYPE": "RELEASE NOTE TYPE",
    "LINT-RN-TEXT": "RELEASE NOTE TEXT",
    "LINT-RN-STATUS": "RELEASE NOTE STATUS",
    "LINT-FF-PRIORITY": "PRIORITY",
    "LINT-CF-PRIORITY": "PRIORITY",
    "LINT-GA-OPEN": "STATUS",
}


def _bullet_line(label: str, statement: str) -> dict[str, Any]:
    return {
        "type": "paragraph",
        "content": [
            {"type": "text", "text": "- "},
            {"type": "text", "text": f"{label}:", "marks": [{"type": "strong"}]},
            {"type": "text", "text": f" {statement}"},
        ],
    }


def _render_value(value: Any) -> str | None:
    """One-line rendering of a written value; None when the value is prose."""
    if is_adf(value):
        return None
    if isinstance(value, dict):
        if "name" in value:
            return str(value["name"])
        if "value" in value:
            return str(value["value"])
        return str(value)
    if isinstance(value, list):
        names = [str(item.get("name")) if isinstance(item, dict) else str(item) for item in value]
        return ", ".join(names)
    return str(value)


def _finding_line(finding: dict[str, Any]) -> tuple[str, str]:
    """One finding as (label, statement): a value line or a human-decision line."""
    label = RULE_LABELS[finding["rule"]]
    evidence = finding.get("evidence") or {}
    if finding.get("decision") == "supported":
        value = finding["set"]["fields"][list(finding["set"]["fields"])[0]]
        basis = str(finding.get("reason") or evidence.get("basis") or "").strip().rstrip(".")
        rendered = _render_value(value)
        if rendered is None:
            return label, f"({basis})."
        return label, f"{rendered} ({basis})."
    options = evidence.get("options")
    if isinstance(options, list) and options:
        joined = "; ".join(str(option) for option in options)
        return label, f"Needs a decision: {joined}."
    question = evidence.get("question")
    if isinstance(question, str) and question.strip():
        return label, f"Missing. {str(question).strip()}"
    basis = str(finding.get("reason") or evidence.get("basis") or "").strip()
    return label, f"Missing. {basis}"


def _bullet_line(label: str, statement: str) -> dict[str, Any]:
    return {
        "type": "paragraph",
        "content": [
            {"type": "text", "text": "- "},
            {"type": "text", "text": f"{label}:", "marks": [{"type": "strong"}]},
            {"type": "text", "text": f" {statement}"},
        ],
    }


def build_comment_adf(issue: dict[str, Any], run_id: str) -> dict[str, Any]:
    """The terse receipt: one consistent one-liner per finding.

    Every line is ``- **<FIELD>:** <statement>.`` — a set line carries the
    value and its terse basis, a missing line carries the one question or
    decision that resolves it. The footer carries the AI attribution and a
    ``v1:`` fingerprint. A retry deduplicates on the exact body; the
    fingerprint is content-addressed for missing-only comments, so a weekly
    sweep that finds the same violation posts nothing new.
    """
    content = [_bullet_line(*_finding_line(finding)) for finding in issue["findings"]]
    content.append(_paragraph([]))
    content.append(_paragraph([_text_node(ATTRIBUTION)]))
    content.append(_paragraph([_text_node(f"v1:{batch_id(issue, run_id)}")]))
    return {"type": "doc", "version": 1, "content": content}


def comment_text(body: Any) -> str:
    return " ".join(_text(body).split())


def comment_markdown(adf: dict[str, Any]) -> str:
    """The receipt comment as Markdown, mirroring the ADF one-to-one."""
    lines: list[str] = []
    for block in adf.get("content", []):
        parts = []
        for node in block.get("content", []):
            text = str(node.get("text") or "")
            if any(mark.get("type") == "strong" for mark in node.get("marks", [])):
                text = f"**{text}**"
            parts.append(text)
        lines.append("".join(parts))
    return "\n".join(lines).strip() + "\n"


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _planned_issue(receipt: dict[str, Any], key: str) -> dict[str, Any]:
    for planned in receipt["plan"]["issues"]:
        if planned["key"] == key:
            return planned
    raise ApplyError(f"{key}: missing from the embedded plan", code=2)


def _fills_for(planned_issue: dict[str, Any]) -> list[str]:
    fills: list[str] = []
    for finding in planned_issue["findings"]:
        label = RULE_LABELS[finding["rule"]]
        if finding.get("decision") == "supported":
            field = list(finding["set"]["fields"])[0]
            rendered = _render_value(finding["set"]["fields"][field]) or "text"
            fills.append(f"{label}={rendered}")
        elif finding.get("decision") == "human_required":
            fills.append(f"{label}: needs a decision")
        elif finding.get("decision") == "insufficient":
            fills.append(f"{label}: missing")
    return fills


def render_start_here(receipt: dict[str, Any], scan_report: dict[str, Any]) -> str:
    counts = receipt.get("counts") or {}
    issues = receipt["issues"]
    if receipt.get("mode") == "dry-run":
        banner = (
            "**Dry run.** Nothing has been written to Jira. The comments in "
            "`comments/` are the exact bodies a confirmed run will post."
        )
    else:
        banner = (
            "**Confirmed run.** Every field was written and read back; comments "
            "carry Red Hat Employee visibility and notify nobody."
        )
    comment_counts: dict[str, int] = {}
    for issue in issues:
        status = (issue.get("comment") or {}).get("status")
        if status:
            comment_counts[status] = comment_counts.get(status, 0) + 1
    lines = [
        f"# Jira lint — {receipt['run_id']}",
        "",
        banner,
        "",
        "## Result",
        "",
        "| Metric | Count |",
        "|---|---|",
        f"| Batch size | {receipt['issue_count']} |",
        f"| Operations | {receipt['operation_count']} |",
    ]
    for status in ("planned", "completed", "blocked", "escalated", "skipped", "failed", "waived"):
        if counts.get(status):
            lines.append(f"| Issues {status} | {counts[status]} |")
    for status in ("planned", "created", "unchanged", "failed"):
        if comment_counts.get(status):
            lines.append(f"| Comments {status} | {comment_counts[status]} |")
    lines += [
        "",
        "## Batch",
        "",
        "| Issue | Status | Fills | Comment |",
        "|---|---|---|---|",
    ]
    for result in issues:
        planned = _planned_issue(receipt, result["key"])
        fills = ", ".join(_fills_for(planned)) or "—"
        lines.append(
            f"| [{result['key']}]({JIRA_HOST}/browse/{result['key']}) | {result['status']} "
            f"| {fills} | [draft](comments/{result['key']}.md) |"
        )
    warnings = scan_report.get("warnings") or []
    if warnings:
        lines += ["", "## Scan warnings", ""]
        lines.extend(f"- {warning}" for warning in warnings)
    lines += [
        "",
        "## Confirm",
        "",
        "```bash",
        "uv run scripts/apply.py --plan <plan.json> --scan-report <scan.json> \\",
        "    --confirm --receipt <receipt.json> --revert-plan <revert.json>",
        "```",
        "",
    ]
    return "\n".join(lines)


def write_run_tree(out_dir: Path, receipt: dict[str, Any], scan_report: dict[str, Any]) -> None:
    """Write the readable review tree, mirroring the rhdh-bug-triage layout.

    ``01-lint/START-HERE.md`` is the decision page; ``01-lint/comments/<KEY>.md``
    holds the exact comment body as Jira will render it — one file per issue.
    """
    root = out_dir / "01-lint"
    _write_text(root / "START-HERE.md", render_start_here(receipt, scan_report))
    for result in receipt["issues"]:
        comment = result.get("comment") or {}
        if comment.get("body") is not None:
            _write_text(
                root / "comments" / f"{result['key']}.md", comment_markdown(comment["body"])
            )


def all_comments(credential: str, key: str) -> list[dict[str, Any]]:
    comments: list[dict[str, Any]] = []
    start = 0
    while True:
        query = urllib.parse.urlencode({"startAt": start, "maxResults": 100})
        payload = (
            request_with_retry(
                f"/rest/api/3/issue/{urllib.parse.quote(key)}/comment?{query}", credential
            )
            or {}
        )
        batch = payload.get("comments") or []
        comments.extend(batch)
        total = int(payload.get("total") or len(comments))
        start += len(batch)
        if not batch or start >= total:
            return comments


def visibility_matches(comment: dict[str, Any]) -> bool:
    visibility = comment.get("visibility") or {}
    return (
        visibility.get("type") == COMMENT_VISIBILITY["type"]
        and visibility.get("value") == COMMENT_VISIBILITY["value"]
    )


def upsert_comment(
    credential: str,
    issue: dict[str, Any],
    run_id: str,
    adf: dict[str, Any],
) -> dict[str, Any]:
    """Post the terse receipt once; a retry with the same body posts nothing.

    The comment body is the dedup key: it is deterministic for the same
    writes and bases, so a retry of the same run maps to the same text and
    posts nothing, and a later batch that would write the same values with
    the same bases finds the same text too. The batch id stays in the receipt
    as run metadata. Comments are always restricted to the ``Red Hat
    Employee`` Jira group and posted with ``notifyUsers=false``.
    """
    key = issue["key"]
    body_text = comment_text(adf)
    expected_batch = batch_id(issue, run_id)

    def is_this_receipt(comment: dict[str, Any]) -> bool:
        text = comment_text(comment.get("body"))
        return COMMENT_MARKER in text and text == body_text

    existing = [comment for comment in all_comments(credential, key) if is_this_receipt(comment)]
    if existing:
        comment = existing[0]
        if not visibility_matches(comment):
            return {
                "key": key,
                "batch": expected_batch,
                "status": "failed",
                "error": "existing comment does not have Red Hat Employee visibility",
            }
        return {
            "key": key,
            "batch": expected_batch,
            "status": "unchanged",
            "comment_id": comment.get("id"),
        }
    created = (
        request_with_retry(
            f"/rest/api/3/issue/{urllib.parse.quote(key)}/comment?notifyUsers=false",
            credential,
            method="POST",
            body={"body": adf, "visibility": COMMENT_VISIBILITY},
        )
        or {}
    )
    verified = [comment for comment in all_comments(credential, key) if is_this_receipt(comment)]
    if not verified:
        return {
            "key": key,
            "batch": expected_batch,
            "status": "failed",
            "error": "comment read-back did not match",
        }
    comment = verified[0]
    if not visibility_matches(comment):
        return {
            "key": key,
            "batch": expected_batch,
            "status": "failed",
            "error": "comment read-back does not have Red Hat Employee visibility",
        }
    return {
        "key": key,
        "batch": expected_batch,
        "status": "created",
        "comment_id": created.get("id") or comment.get("id"),
    }


def _finding_outcome(
    finding: dict[str, Any],
    status: str,
    *,
    before: Any = None,
    after: Any = None,
    error: str | None = None,
) -> dict[str, Any]:
    outcome = {
        "rule": finding["rule"],
        "action": finding["action"],
        "decision": finding["decision"],
        "status": status,
    }
    outcome["before"] = before
    outcome["after"] = after
    outcome["before_display"] = normalize(before)
    outcome["after_display"] = normalize(after)
    if error:
        outcome["error"] = error
    return outcome


def run_issue(
    credential: str,
    issue: dict[str, Any],
    fields: dict[str, str],
    run_id: str,
    stopped_rules: set[str],
    dry_run: bool,
    *,
    read=None,
) -> dict[str, Any]:
    """Run one planned issue. ``read`` defaults to the live Jira reader;
    snapshot previews pass a reader that resolves against the snapshot."""
    read = read or read_issue
    key = issue["key"]
    result: dict[str, Any] = {
        "key": key,
        "status": "pending",
        "findings": [],
        "comment": None,
    }
    field_ids = _issue_fields(issue, fields)
    try:
        current = read(credential, key, field_ids)
    except ApplyError as exc:
        if exc.status in {401, 403}:
            raise FatalRunError(str(exc)) from exc
        result.update(status="failed", error=str(exc))
        return result
    in_scope, scope_error = issue_in_scope(current, issue)
    if not in_scope:
        result.update(status="skipped", error=scope_error)
        return result

    decision_status = {
        "insufficient": "blocked",
        "human_required": "escalated",
        "waived": "waived",
    }
    for finding in issue["findings"]:
        if finding.get("decision") != "supported":
            result["findings"].append(
                _finding_outcome(finding, decision_status[finding["decision"]])
            )
    supported = [finding for finding in issue["findings"] if finding.get("decision") == "supported"]
    if not supported:
        decisions = {finding["decision"] for finding in issue["findings"]}
        if "insufficient" in decisions:
            result["status"] = "blocked"
        elif "human_required" in decisions:
            result["status"] = "escalated"
        else:
            # An honoured exemption needs no explanation on the issue.
            result["status"] = "waived"
            return result
        adf = build_comment_adf(issue, run_id)
        if dry_run:
            result["comment"] = {
                "key": key,
                "batch": batch_id(issue, run_id),
                "status": "planned",
                "body": adf,
            }
            return result
        try:
            comment_outcome = upsert_comment(credential, issue, run_id, adf)
        except ApplyError as exc:
            if exc.status == 401:
                raise FatalRunError(str(exc)) from exc
            result.update(status="failed", error=f"comment failed: {exc}")
            return result
        result["comment"] = comment_outcome
        if comment_outcome.get("status") == "failed":
            result["status"] = "failed"
        return result

    for finding in supported:
        if finding["rule"] != "LINT-PRIORITY":
            continue
        priority = finding["set"]["fields"]["priority"].get("name")
        if priority not in PRIORITIES_INHERITED:
            continue
        parent_key = finding["evidence"].get("parent")
        current_parent = (current.get("fields") or {}).get("parent") or {}
        if current_parent.get("key") != parent_key:
            result.update(
                status="skipped",
                error=f"parent changed from {parent_key} to {current_parent.get('key') or 'unknown'}",
            )
            return result
        try:
            parent_issue = read(credential, str(parent_key), ["priority"])
        except ApplyError as exc:
            if exc.status in {401, 403}:
                raise FatalRunError(str(exc)) from exc
            result.update(status="failed", error=str(exc))
            return result
        parent_priority = ((parent_issue.get("fields") or {}).get("priority") or {}).get("name")
        if parent_priority != priority:
            result.update(
                status="skipped",
                error=f"parent priority changed from {priority} to {parent_priority or 'unknown'}",
            )
            return result

    payload: dict[str, Any] = {}
    before_values: dict[str, Any] = {}
    for finding in supported:
        rule = finding["rule"]
        if rule in stopped_rules:
            result["findings"].append(
                _finding_outcome(finding, "skipped", error="rule stopped earlier in run")
            )
            result["status"] = "skipped"
            return result
        field = list(finding["set"]["fields"])[0]
        current_value = (current.get("fields") or {}).get(field)
        before_values[field] = current_value
        if not precondition_holds(finding["precondition"], current_value, rule):
            result["findings"].append(
                _finding_outcome(
                    finding,
                    "skipped",
                    before=current_value,
                    error="precondition failed",
                )
            )
            result["status"] = "skipped"
            return result
        payload[field] = finding["set"]["fields"][field]

    if dry_run:
        result["status"] = "planned"
        result["payload"] = {"fields": payload}
        result["comment"] = {
            "key": key,
            "batch": batch_id(issue, run_id),
            "status": "planned",
            "body": build_comment_adf(issue, run_id),
        }
        return result

    try:
        write_issue(credential, key, payload)
    except ApplyError as exc:
        if exc.status == 401:
            raise FatalRunError(str(exc)) from exc
        if exc.status in {400, 403, 429}:
            stopped_rules.update(finding["rule"] for finding in supported)
        result.update(status="failed", error=str(exc))
        return result

    try:
        after = read(credential, key, field_ids)
    except ApplyError as exc:
        if exc.status in {401, 403}:
            raise FatalRunError(str(exc)) from exc
        result.update(status="failed", error=f"write accepted but read-back failed: {exc}")
        return result

    result["updated_after"] = (after.get("fields") or {}).get("updated")
    mismatches = []
    for finding in supported:
        field = list(finding["set"]["fields"])[0]
        expected = finding["set"]["fields"][field]
        actual = (after.get("fields") or {}).get(field)
        if values_match(expected, actual):
            result["findings"].append(
                _finding_outcome(finding, "completed", before=before_values[field], after=actual)
            )
        else:
            mismatches.append(
                {
                    "rule": finding["rule"],
                    "field": field,
                    "expected": normalize(expected),
                    "actual": normalize(actual),
                }
            )
    if mismatches:
        stopped_rules.update(finding["rule"] for finding in supported)
        result.update(status="failed", error="read-back did not match", mismatches=mismatches)
        return result

    adf = build_comment_adf(issue, run_id)
    try:
        comment_outcome = upsert_comment(credential, issue, run_id, adf)
    except ApplyError as exc:
        if exc.status == 401:
            raise FatalRunError(str(exc)) from exc
        result.update(status="failed", error=f"comment failed: {exc}")
        return result
    result["comment"] = comment_outcome
    try:
        post_comment = read(credential, key, field_ids)
        result["updated_after"] = (post_comment.get("fields") or {}).get("updated")
    except ApplyError as exc:
        if exc.status in {401, 403}:
            raise FatalRunError(str(exc)) from exc
        result.update(status="failed", error=f"post-comment read failed: {exc}")
        return result
    result["status"] = "failed" if comment_outcome.get("status") == "failed" else "completed"
    return result


def build_revert_plan(plan: dict[str, Any], receipt: dict[str, Any]) -> dict[str, Any]:
    issues = []
    for issue_result in receipt.get("issues", []):
        key = issue_result.get("key")
        planned_issue = next((item for item in plan["issues"] if item["key"] == key), None)
        if not planned_issue:
            continue
        findings = []
        for outcome in issue_result.get("findings", []):
            rule = outcome.get("rule")
            planned_finding = next(
                (item for item in planned_issue["findings"] if item["rule"] == rule), None
            )
            if not planned_finding or outcome.get("status") != "completed":
                continue
            field = list(planned_finding["set"]["fields"])[0]
            before = outcome.get("before")
            after = planned_finding["set"]["fields"][field]
            findings.append(
                {
                    "rule": rule,
                    "action": planned_finding["action"],
                    "decision": "supported",
                    "evidence": planned_finding["evidence"],
                    "reason": f"revert {rule} on {key}",
                    "set": {"fields": {field: before}},
                    "precondition": {"field": field, "state": "equals", "value": after},
                }
            )
        if findings:
            updated_after = issue_result.get("updated_after") or planned_issue["expected_updated"]
            issues.append(
                {**planned_issue, "findings": findings, "expected_updated": updated_after}
            )
    return {
        "schema": 2,
        "run_id": f"revert-{plan['run_id']}",
        "revert": True,
        "scan_digest": plan["scan_digest"],
        "scope": plan["scope"],
        "fields": plan["fields"],
        "issues": issues,
    }


def lock_path_for(receipt_path: str) -> Path:
    return Path(f"{receipt_path}.lock")


def acquire_run_lock(receipt_path: str, run_id: str) -> Path:
    """Fail closed when another run holds the receipt.

    A single-host advisory lock: an automated runner must not run two confirmed
    sweeps against the same receipt at once. A retry with the same run_id — the
    documented recovery after an interrupted run — re-takes the lock; a
    different run_id is refused until the stale lock is removed by hand. There
    is no cross-host coordination; see references/cadence.md.
    """
    lock = lock_path_for(receipt_path)
    payload = json.dumps(
        {
            "run_id": run_id,
            "pid": os.getpid(),
            "started": datetime.now().isoformat(timespec="seconds"),
        }
    )
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        try:
            existing = json.loads(lock.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = {}
        if existing.get("run_id") != run_id:
            raise ApplyError(
                f"another lint run holds {lock} (run_id {existing.get('run_id', 'unknown')}); "
                "wait for it to finish, or remove the file if that run is dead",
                code=2,
            )
        try:
            lock.write_text(payload + "\n", encoding="utf-8")
        except OSError as exc:
            raise ApplyError(f"could not refresh the run lock {lock}: {exc}", code=2) from exc
        return lock
    except OSError as exc:
        raise ApplyError(f"could not create the run lock {lock}: {exc}", code=2) from exc
    with os.fdopen(descriptor, "w") as handle:
        handle.write(payload + "\n")
    return lock


def release_run_lock(lock: Path) -> None:
    try:
        lock.unlink()
    except OSError:
        pass


def write_json_atomic(path: str, value: Any) -> None:
    target = Path(path)
    temporary = Path(f"{target}.tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temporary.replace(target)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply a hardened Jira lint remediation plan.")
    parser.add_argument("--plan", required=True, help="Path to the schema 2 plan JSON.")
    parser.add_argument(
        "--scan-report",
        required=True,
        help="Path to the scan.py JSON report the plan was built from.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Check everything and write nothing. This is the default mode.",
    )
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Write to Jira. Without this flag nothing is written.",
    )
    parser.add_argument("--receipt", help="Required with --confirm.")
    parser.add_argument("--revert-plan", help="Required with --confirm.")
    parser.add_argument(
        "--out",
        help="Run root for the readable review tree (writes 01-lint/, mirroring rhdh-bug-triage).",
    )
    parser.add_argument(
        "--snapshot",
        help="Host-prepared snapshot JSON: preview against it with no Jira credentials. Implies dry-run.",
    )
    args = parser.parse_args(argv)

    if args.dry_run and args.confirm:
        print("choose either --dry-run or --confirm, not both", file=sys.stderr)
        return 2
    if args.snapshot and args.confirm:
        print(
            "--snapshot is a preview mode; --confirm requires the live executor",
            file=sys.stderr,
        )
        return 2
    dry_run = not args.confirm
    if args.confirm and not args.receipt:
        print("--receipt is required with --confirm", file=sys.stderr)
        return 2
    if args.confirm and not args.revert_plan:
        print("--revert-plan is required with --confirm", file=sys.stderr)
        return 2

    try:
        plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
        report = json.loads(Path(args.scan_report).read_text(encoding="utf-8"))
        if args.snapshot:
            try:
                snapshot = load_snapshot(args.snapshot)
            except ScanError as exc:
                print(str(exc), file=sys.stderr)
                return exc.code
        else:
            snapshot = None
        issues, issue_count, operation_count = validate_plan(plan)
        verify_scan_report(plan, report)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"cannot read plan or scan report: {exc}", file=sys.stderr)
        return 2
    except ApplyError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code

    credential: str | None = None
    snapshot_reader = None
    try:
        if snapshot is not None:
            # Preview mode: the host fetched everything; no credentials exist here.
            resolved, missing = resolve_fields_from_raw(snapshot["fields"])
            validate_field_mapping(plan, resolved, missing)
            index = {str(item.get("key")): item for item in snapshot["issues"]}

            def snapshot_reader(credential, key, field_ids):
                record = index.get(str(key))
                if record is None:
                    raise ApplyError(
                        f"{key} is not present in the snapshot; refetch it to preview this issue",
                        code=2,
                    )
                return record

        else:
            credential = load_email_token()
            resolved, missing = resolve_custom_fields(credential, FIELD_NAMES)
            validate_field_mapping(plan, resolved, missing)
    except JiraClientError as exc:
        print(str(exc), file=sys.stderr)
        return 4
    except ApplyError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code

    lock: Path | None = None
    if args.confirm:
        try:
            lock = acquire_run_lock(args.receipt, plan["run_id"])
        except ApplyError as exc:
            print(str(exc), file=sys.stderr)
            return exc.code

    stopped_rules: set[str] = set()
    results: list[dict[str, Any]] = []
    fatal_error: str | None = None
    counts = {
        "completed": 0,
        "planned": 0,
        "skipped": 0,
        "failed": 0,
        "blocked": 0,
        "escalated": 0,
        "waived": 0,
    }

    def render_receipt() -> dict[str, Any]:
        receipt = {
            "schema": 2,
            "run_id": plan["run_id"],
            "plan_hash": plan_hash(plan),
            "scan_digest": plan["scan_digest"],
            "jira_host": JIRA_HOST,
            "generated": datetime.now().isoformat(timespec="seconds"),
            "mode": "dry-run" if dry_run else "apply",
            "scope": plan["scope"],
            "fields": plan["fields"],
            "plan": plan,
            "counts": counts,
            "issue_count": issue_count,
            "operation_count": operation_count,
            "stopped_rules": sorted(stopped_rules),
            "issues": results,
        }
        if snapshot is not None:
            receipt["snapshot"] = {"path": args.snapshot, "generated": snapshot.get("generated")}
        if fatal_error:
            receipt["fatal_error"] = fatal_error
        return receipt

    if args.confirm:
        # Persist the mutation intent before the first write: an interrupted
        # run leaves the plan, its hash, and every result already applied.
        write_json_atomic(args.receipt, render_receipt())

    for issue in issues:
        try:
            result = run_issue(
                credential,
                issue,
                plan["fields"],
                plan["run_id"],
                stopped_rules,
                dry_run,
                read=snapshot_reader,
            )
            results.append(result)
            counts[result["status"]] = counts.get(result["status"], 0) + 1
        except FatalRunError as exc:
            fatal_error = str(exc)
            break

        if args.receipt:
            write_json_atomic(args.receipt, render_receipt())
        if args.confirm and args.revert_plan:
            revert = build_revert_plan(plan, render_receipt())
            if revert["issues"]:
                write_json_atomic(args.revert_plan, revert)

    if lock is not None:
        release_run_lock(lock)

    if args.receipt:
        write_json_atomic(args.receipt, render_receipt())
        print(f"receipt written to {args.receipt}")
    else:
        print(json.dumps(render_receipt(), indent=2))

    if args.out:
        try:
            write_run_tree(Path(args.out), render_receipt(), report)
            print(f"review tree written to {args.out}/01-lint")
        except (OSError, ApplyError) as exc:
            print(f"could not write the review tree: {exc}", file=sys.stderr)
            return 2

    if args.confirm and args.revert_plan:
        revert = build_revert_plan(plan, render_receipt())
        if revert["issues"]:
            write_json_atomic(args.revert_plan, revert)
            print(f"revert plan written to {args.revert_plan}")

    return 1 if fatal_error or counts["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
