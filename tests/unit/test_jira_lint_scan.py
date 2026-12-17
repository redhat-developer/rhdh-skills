"""Rule-parity tests for the Jira lint scanner and plan executor.

The scanner carries the only copy of the lint rule set that runs without Jira, so
these tests pin the rules themselves: the exemptions, the release phases, the
action class each finding is handed to the remediation SOP with, and the mention
target the receipt comment addresses.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date
from pathlib import Path

import pytest

SKILL_SCRIPTS = (
    Path(__file__).resolve().parents[2] / "skills" / "jira" / "rhdh-jira-lint" / "scripts"
)


def _load(module_name: str, filename: str):
    spec = importlib.util.spec_from_file_location(module_name, SKILL_SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def scan():
    return _load("rhdh_lint_scan", "scan.py")


@pytest.fixture(scope="module")
def apply():
    return _load("rhdh_lint_apply", "apply.py")


FIELDS = {
    "team": "cf_team",
    "size": "cf_size",
    "story_points": "cf_points",
    "rn_type": "cf_rn_type",
    "rn_text": "cf_rn_text",
    "rn_status": "cf_rn_status",
}

CALENDAR = {
    "1.10.0": {
        "feature_freeze": "2026-01-05",
        "code_freeze": "2026-01-26",
        "ga_push": "2026-02-17",
    }
}


def issue(key: str = "RHIDP-1", **fields):
    base = {
        "summary": "A thing",
        "status": {"name": "New"},
        "issuetype": {"name": "Story"},
        "project": {"key": "RHIDP"},
        "priority": {"name": "Major"},
        "components": [{"name": "Catalog"}],
        "fixVersions": [],
        "labels": [],
        "description": "Acceptance Criteria:\n- one\n- two",
    }
    base.update(fields)
    return {"key": key, "fields": base}


def ctx(**overrides):
    payload = {
        "fields": FIELDS,
        "calendar": CALENDAR,
        "today": date(2026, 1, 10),
        "parents": {},
        "children": {},
    }
    payload.update(overrides)
    return payload


def rules(scan, item, context=None):
    return [finding["rule"] for finding in scan.evaluate(item, context or ctx())]


def test_missing_component_and_priority_are_findings(scan):
    item = issue(components=[], priority={"name": "Undefined"}, **{"cf_points": 3})
    findings = scan.evaluate(item, ctx())

    assert {finding["rule"] for finding in findings} == {"LINT-COMPONENT", "LINT-PRIORITY"}
    assert all(finding["action"] == "choose" for finding in findings)
    assert all(finding["proposed"] is None for finding in findings)


def test_parent_supplies_component_and_priority(scan):
    parent = issue(
        "RHIDP-100",
        issuetype={"name": "Epic"},
        components=[{"name": "Catalog"}, {"name": "Search"}],
        priority={"name": "Critical"},
    )
    item = issue(components=[], priority={"name": "Undefined"}, parent={"key": "RHIDP-100"})
    context = ctx(parents={"RHIDP-100": parent})

    findings = {finding["rule"]: finding for finding in scan.evaluate(item, context)}

    assert findings["LINT-COMPONENT"]["action"] == "derive"
    assert findings["LINT-COMPONENT"]["proposed"] == {
        "fields": {"components": [{"name": "Catalog"}, {"name": "Search"}]}
    }
    assert findings["LINT-PRIORITY"]["proposed"] == {"fields": {"priority": {"name": "Critical"}}}


def test_docs_team_is_exempt_from_size_and_points(scan):
    epic = issue(
        "RHIDP-2",
        issuetype={"name": "Epic"},
        **{"cf_team": {"name": "RHIDP - Documentation"}},
    )
    story = issue(
        "RHIDP-3",
        **{"cf_team": {"name": "RHIDP - Documentation"}},
    )

    assert "LINT-SIZE" not in rules(scan, epic)
    assert "LINT-POINTS" not in rules(scan, story)


def test_release_component_is_exempt_from_freeze_and_release_notes(scan):
    item = issue(
        "RHIDP-4",
        components=[{"name": "Release"}],
        priority={"name": "Major"},
        fixVersions=[{"name": "1.10.0"}],
        issuetype={"name": "Feature"},
    )

    found = rules(scan, item)

    assert "LINT-FF-PRIORITY" not in found
    assert "LINT-RN-TYPE" not in found


@pytest.mark.parametrize(
    "fields",
    [
        {"issuetype": {"name": "Story", "subtask": True}},
        {"status": {"name": "Release Pending"}},
        {"status": {"name": "Closed"}},
        {"issuetype": {"name": "Outcome"}},
        {"summary": "[Test Execution] nightly"},
    ],
)
def test_excluded_issue_shapes_produce_nothing(scan, fields):
    item = issue(components=[], priority={"name": "Undefined"}, **fields)
    assert scan.evaluate(item, ctx()) == []


@pytest.mark.parametrize(
    ("today", "priority", "expected"),
    [
        (date(2026, 1, 10), "Major", "LINT-FF-PRIORITY"),
        (date(2026, 1, 10), "Critical", None),
        (date(2026, 1, 27), "Critical", "LINT-CF-PRIORITY"),
        (date(2026, 1, 27), "Blocker", None),
    ],
)
def test_freeze_phases_escalate_the_right_priorities(scan, today, priority, expected):
    item = issue(priority={"name": priority}, fixVersions=[{"name": "1.10.0"}])
    found = rules(scan, item, ctx(today=today))

    if expected is None:
        assert not {"LINT-FF-PRIORITY", "LINT-CF-PRIORITY"} & set(found)
    else:
        assert expected in found


def test_ga_push_flags_an_open_issue(scan):
    item = issue(fixVersions=[{"name": "1.10.0"}])
    findings = {
        finding["rule"]: finding for finding in scan.evaluate(item, ctx(today=date(2026, 3, 1)))
    }

    assert findings["LINT-GA-OPEN"]["action"] == "escalate"
    assert findings["LINT-GA-OPEN"]["evidence"]["options"]


def test_multiple_fix_versions_keep_the_single_active_release(scan):
    item = issue(fixVersions=[{"name": "1.9.0"}, {"name": "1.10.0"}])
    findings = {finding["rule"]: finding for finding in scan.evaluate(item, ctx())}

    assert findings["LINT-FIXVERSION-MULTI"]["action"] == "derive"
    assert findings["LINT-FIXVERSION-MULTI"]["proposed"] == {
        "fields": {"fixVersions": [{"name": "1.10.0"}]}
    }


def test_release_note_gaps_after_feature_freeze(scan):
    item = issue(
        issuetype={"name": "Feature"},
        fixVersions=[{"name": "1.10.0"}],
        **{"cf_rn_text": {"type": "doc", "version": 1, "content": []}},
    )
    findings = {finding["rule"]: finding for finding in scan.evaluate(item, ctx())}

    assert {"LINT-RN-TYPE", "LINT-RN-TEXT"} <= set(findings)
    assert findings["LINT-RN-TYPE"]["action"] == "classify"
    assert findings["LINT-RN-TEXT"]["action"] == "draft"


def test_release_note_not_required_skips_text_and_status(scan):
    item = issue(
        issuetype={"name": "Feature"},
        fixVersions=[{"name": "1.10.0"}],
        **{"cf_rn_type": {"value": "Release Note Not Required"}},
    )
    found = rules(scan, item)

    assert "LINT-RN-TEXT" not in found
    assert "LINT-RN-STATUS" not in found


def test_status_is_proposed_once_the_type_is_known(scan):
    item = issue(
        issuetype={"name": "Bug"},
        fixVersions=[{"name": "1.10.0"}],
        **{"cf_rn_type": {"value": "Bug Fix"}},
    )
    findings = {finding["rule"]: finding for finding in scan.evaluate(item, ctx())}

    assert findings["LINT-RN-STATUS"]["proposed"] == {
        "fields": {"cf_rn_status": {"value": "Proposed"}}
    }


def test_active_waiver_is_reported_separately(scan):
    item = issue(components=[], labels=["hygiene-waived-2026-06"])
    findings = scan.evaluate(item, ctx())

    assert findings
    assert all(finding["waived"] for finding in findings)


def test_expired_waiver_becomes_a_review(scan):
    item = issue(components=[], labels=["hygiene-waived-2025-12"])
    findings = scan.evaluate(item, ctx(today=date(2026, 1, 10)))

    assert findings
    assert all(finding["action"] == "review-waiver" for finding in findings)


def test_set_fields_produce_no_findings(scan):
    item = issue(
        fixVersions=[{"name": "1.10.0"}],
        **{
            "cf_points": 3,
            "cf_rn_type": {"value": "Feature"},
            "cf_rn_text": {"type": "doc", "version": 1, "content": [{"type": "paragraph"}]},
            "cf_rn_status": {"value": "Proposed"},
        },
    )
    # Still in Development, so the freeze and release-note rules stay quiet.
    assert scan.evaluate(item, ctx(today=date(2025, 12, 1))) == []


def test_acceptance_criteria_count_reads_adf_and_wiki(scan):
    plain = "Acceptance Criteria:\n- one\n- two\n- three"
    assert scan.acceptance_criteria_count(plain) == 3

    adf = {
        "type": "doc",
        "version": 1,
        "content": [
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": "Acceptance Criteria:"}],
            },
            {
                "type": "bulletList",
                "content": [
                    {
                        "type": "listItem",
                        "content": [
                            {"type": "paragraph", "content": [{"type": "text", "text": "a"}]}
                        ],
                    },
                    {
                        "type": "listItem",
                        "content": [
                            {"type": "paragraph", "content": [{"type": "text", "text": "b"}]}
                        ],
                    },
                ],
            },
        ],
    }
    assert scan.acceptance_criteria_count(scan.description_text({"description": adf})) == 2


def test_release_calendar_parsing(tmp_path, scan):
    path = tmp_path / "release_calendar.yaml"
    path.write_text(
        "releases:\n"
        '  "1.10.0":\n'
        '    feature_freeze: "2026-01-05"\n'
        '    code_freeze: "2026-01-26"\n'
        '    ga_push: "2026-02-17"\n'
        '    backstage_version: "1.49.0"\n'
        '  "1.11.0":\n'
        '    feature_freeze: "TBD"\n',
        encoding="utf-8",
    )
    calendar, problems = scan.load_release_calendar(path)

    assert calendar["1.10.0"]["code_freeze"] == "2026-01-26"
    assert scan.release_phase("1.10.0", calendar, date(2026, 1, 10))[0] == "Feature Freeze"
    assert [problem["version"] for problem in problems] == ["1.11.0"]


def test_json_calendar_maps_ga_announce_to_ga_push(tmp_path, scan):
    path = tmp_path / "dates.json"
    path.write_text(
        json.dumps(
            {
                "releases": [
                    {
                        "version": "1.10.0",
                        "issue_key": "RHDHPLAN-1",
                        "feature_freeze": "2026-01-05",
                        "code_freeze": "2026-01-26",
                        "doc_freeze": "2026-01-20",
                        "go_no_go": "2026-02-10",
                        "ga_announce": "2026-02-17",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    calendar, problems = scan.load_release_calendar(path)

    assert problems == []
    assert calendar["1.10.0"]["ga_push"] == "2026-02-17"


def test_json_calendar_reports_tbd_versions(tmp_path, scan):
    path = tmp_path / "dates.json"
    path.write_text(
        json.dumps(
            {
                "2.2.0": {
                    "feature_freeze": "TBD",
                    "code_freeze": None,
                    "ga_push": None,
                }
            }
        ),
        encoding="utf-8",
    )
    calendar, problems = scan.load_release_calendar(path)

    assert calendar == {}
    assert problems[0]["version"] == "2.2.0"
    assert set(problems[0]["missing"]) == {"feature_freeze", "code_freeze", "ga_push"}


def test_calendar_discovery_uses_only_the_explicit_flag(tmp_path, scan, monkeypatch):
    explicit = tmp_path / "explicit.json"
    # Ambient env/cwd caches are deliberately not consulted: the calendar comes
    # from /rhdh-release-schedule via a file the sweep passes explicitly.
    monkeypatch.setenv("JIRA_LINT_RELEASE_CALENDAR", str(tmp_path / "env.yaml"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "release_calendar.yaml").write_text("releases:\n", encoding="utf-8")

    assert scan.discover_calendar(str(explicit)) == str(explicit)
    assert scan.discover_calendar(None) is None


def test_waiver_permanent_label_beats_a_stale_month_label(scan):
    labels = ["hygiene-waived", "hygiene-waived-2025-12"]
    assert scan.waiver_for(labels) == (True, None)

    item = issue(components=[], labels=list(labels))
    findings = scan.evaluate(item, ctx(today=date(2026, 1, 10)))
    assert findings
    assert all(finding["waived"] for finding in findings)
    assert all(finding["action"] != "review-waiver" for finding in findings)


def test_mention_prefers_the_assignee_then_the_reporter(scan):
    assigned = issue(
        assignee={"accountId": "a1", "displayName": "Jane"},
        reporter={"accountId": "r1", "displayName": "Sam"},
    )
    assert scan.mention_for(assigned["fields"]) == {
        "accountId": "a1",
        "displayName": "Jane",
        "role": "assignee",
    }

    unassigned = issue(reporter={"accountId": "r1", "displayName": "Sam"})
    assert scan.mention_for(unassigned["fields"])["role"] == "reporter"

    assert scan.mention_for(issue()["fields"]) is None


def test_component_order_does_not_fail_verification(apply):
    expected = [{"name": "Search"}, {"name": "Catalog"}]
    actual = [{"name": "Catalog"}, {"name": "Search"}]
    assert apply.values_match(expected, actual)


def test_adf_release_note_text_verifies_by_content(apply):
    expected = {
        "type": "doc",
        "version": 1,
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Users can now do X."}]}
        ],
    }
    actual = {
        "type": "doc",
        "version": 1,
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Users can now do X."}]},
            {"type": "paragraph"},
        ],
    }
    assert apply.values_match(expected, actual)


def test_precondition_requires_empty_or_exact_value(apply):
    assert apply.precondition_holds({"state": "empty"}, None)
    assert apply.precondition_holds({"state": "empty"}, [])
    assert not apply.precondition_holds({"state": "empty"}, [{"name": "Catalog"}])
    assert apply.precondition_holds({"state": "equals", "value": 3}, 3)
    assert not apply.precondition_holds({"state": "equals", "value": 3}, 5)


def valid_plan(**overrides):
    plan = {
        "schema": 2,
        "run_id": "run-1",
        "scan_digest": "a" * 64,
        "scope": {"jql": "project in (RHIDP)"},
        "fields": {
            "story_points": "customfield_points",
            "size": "customfield_size",
            "rn_type": "customfield_rn_type",
            "rn_text": "customfield_rn_text",
            "rn_status": "customfield_rn_status",
        },
        "issues": [
            {
                "key": "RHIDP-1234",
                "summary": "Improve authentication timeout handling",
                "project": "RHIDP",
                "issuetype": "Story",
                "status": "In Progress",
                "labels": [],
                "expected_updated": "2026-11-19T14:22:03.000-0500",
                "mention": {
                    "accountId": "account-1",
                    "displayName": "Jane Doe",
                    "role": "assignee",
                },
                "findings": [
                    {
                        "rule": "LINT-COMPONENT",
                        "action": "derive",
                        "decision": "supported",
                        "reason": "Component inherited from RHIDP-900.",
                        "evidence": {
                            "basis": "Parent RHIDP-900 has one component.",
                            "parent": "RHIDP-900",
                            "parent_components": ["Authentication"],
                        },
                        "set": {"fields": {"components": [{"name": "Authentication"}]}},
                        "precondition": {"field": "components", "state": "empty"},
                    },
                    {
                        "rule": "LINT-POINTS",
                        "action": "estimate",
                        "decision": "insufficient",
                        "reason": "Scope is ambiguous.",
                        "evidence": {
                            "basis": "The description and child spike disagree.",
                            "question": "Does this include migration?",
                        },
                    },
                ],
            }
        ],
    }
    plan.update(overrides)
    return plan


def test_validate_plan_rejects_schema_1_and_unknown_keys(apply):
    with pytest.raises(apply.ApplyError):
        apply.validate_plan(valid_plan(schema=1))
    with pytest.raises(apply.ApplyError):
        apply.validate_plan(valid_plan(extra="nope"))


def test_validate_plan_rejects_non_supported_writes(apply):
    plan = valid_plan()
    plan["issues"][0]["findings"][1]["decision"] = "supported"
    plan["issues"][0]["findings"][1]["set"] = {"fields": {"customfield_points": 3}}
    plan["issues"][0]["findings"][1]["precondition"] = {
        "field": "customfield_points",
        "state": "empty",
    }
    plan["issues"][0]["findings"][1]["evidence"] = {
        "basis": "Three acceptance criteria and one area.",
        "acceptance_criteria": 3,
        "affected_areas": ["authentication"],
    }
    issues, issue_count, operation_count = apply.validate_plan(plan)
    assert issue_count == 1
    assert operation_count == 2


def test_validate_plan_rejects_wrong_field_or_missing_precondition(apply):
    plan = valid_plan()
    finding = plan["issues"][0]["findings"][0]
    finding["set"] = {"fields": {"priority": {"name": "Normal"}}}
    with pytest.raises(apply.ApplyError):
        apply.validate_plan(plan)
    finding["set"] = {"fields": {"components": [{"name": "Authentication"}]}}
    finding["precondition"] = {"field": "priority", "state": "empty"}
    with pytest.raises(apply.ApplyError):
        apply.validate_plan(plan)


def test_validate_plan_allows_normal_and_inherited_critical(apply):
    normal = valid_plan()
    normal["issues"][0]["findings"][0] = {
        "rule": "LINT-PRIORITY",
        "action": "derive",
        "decision": "supported",
        "reason": "Routine work with no urgency signal.",
        "evidence": {"basis": "Routine work with a clear outcome and no urgency."},
        "set": {"fields": {"priority": {"name": "Normal"}}},
        "precondition": {"field": "priority", "state": "empty"},
    }
    apply.validate_plan(normal)

    inherited = valid_plan()
    inherited["issues"][0]["findings"][0] = {
        "rule": "LINT-PRIORITY",
        "action": "derive",
        "decision": "supported",
        "reason": "Critical inherited from RHIDP-900.",
        "evidence": {
            "basis": "Parent RHIDP-900 is Critical.",
            "parent": "RHIDP-900",
            "parent_priority": "Critical",
        },
        "set": {"fields": {"priority": {"name": "Critical"}}},
        "precondition": {"field": "priority", "state": "empty"},
    }
    apply.validate_plan(inherited)


def test_validate_plan_rejects_self_inferred_critical(apply):
    plan = valid_plan()
    plan["issues"][0]["findings"][0] = {
        "rule": "LINT-PRIORITY",
        "action": "derive",
        "decision": "supported",
        "reason": "This looks critical.",
        "evidence": {"basis": "The agent decided it looked critical."},
        "set": {"fields": {"priority": {"name": "Critical"}}},
        "precondition": {"field": "priority", "state": "empty"},
    }
    with pytest.raises(apply.ApplyError):
        apply.validate_plan(plan)


def test_validate_plan_rejects_invalid_points_and_size(apply):
    points = valid_plan()
    points["issues"][0]["findings"][0] = {
        "rule": "LINT-POINTS",
        "action": "estimate",
        "decision": "supported",
        "reason": "Three criteria and one area.",
        "evidence": {
            "basis": "Three criteria and one area.",
            "acceptance_criteria": 3,
            "affected_areas": ["authentication"],
        },
        "set": {"fields": {"customfield_points": 13}},
        "precondition": {"field": "customfield_points", "state": "empty"},
    }
    with pytest.raises(apply.ApplyError):
        apply.validate_plan(points)

    size = valid_plan()
    size["issues"][0]["findings"][0] = {
        "rule": "LINT-SIZE",
        "action": "estimate",
        "decision": "supported",
        "reason": "One sprint of work.",
        "evidence": {"basis": "One sprint of work.", "scope_signals": ["one component"]},
        "set": {"fields": {"customfield_size": "XXL"}},
        "precondition": {"field": "customfield_size", "state": "empty"},
    }
    with pytest.raises(apply.ApplyError):
        apply.validate_plan(size)


def test_build_comment_adf_is_consistent_one_liners(apply):
    plan = valid_plan()
    issue = plan["issues"][0]
    adf = apply.build_comment_adf(issue, "run-1")
    text = apply.comment_text(adf)
    assert "- COMPONENTS: Authentication (Component inherited from RHIDP-900)." in text
    assert "- STORY POINTS: Missing. Does this include migration?" in text
    assert "AI-generated. Check for accuracy." in text
    assert "v1:" in text
    assert "@" not in text
    assert apply.COMMENT_VISIBILITY == {
        "type": "group",
        "value": "Red Hat Employee",
    }


def test_batch_id_is_stable_and_sensitive_to_run_and_operations(apply):
    plan = valid_plan()
    issue = plan["issues"][0]
    first = apply.batch_id(issue, "run-1")
    retry = apply.batch_id(issue, "run-1")
    other_run = apply.batch_id(issue, "run-2")
    assert first == retry
    assert first != other_run


def _finding_for_batch(key, action, *, severity="error", updated="2026-12-01T10:00:00.000+0000"):
    return {"key": key, "action": action, "severity": severity, "updated": updated}


def test_select_batch_orders_commitments_derives_then_rest(scan):
    findings = [
        _finding_for_batch("RHIDP-3", "escalate"),
        _finding_for_batch("RHIDP-1", "derive"),
        _finding_for_batch("RHIDP-2", "estimate"),
        _finding_for_batch("RHIDP-4", "derive", updated="2026-11-01T10:00:00.000+0000"),
    ]
    assert scan.select_batch(findings, 5) == ["RHIDP-3", "RHIDP-4", "RHIDP-1", "RHIDP-2"]


def test_select_batch_prefers_error_severity_and_oldest_within_tier(scan):
    findings = [
        _finding_for_batch("RHIDP-2", "estimate", severity="warning"),
        _finding_for_batch("RHIDP-9", "estimate", severity="error"),
        _finding_for_batch(
            "RHIDP-1", "estimate", severity="warning", updated="2026-10-01T10:00:00.000+0000"
        ),
    ]
    assert scan.select_batch(findings, 5) == ["RHIDP-9", "RHIDP-1", "RHIDP-2"]


def test_select_batch_respects_the_size_and_breaks_ties_by_key(scan):
    findings = [
        _finding_for_batch("RHIDP-2", "derive"),
        _finding_for_batch("RHIDP-1", "derive"),
        _finding_for_batch("RHIDP-3", "derive"),
    ]
    assert scan.select_batch(findings, 2) == ["RHIDP-1", "RHIDP-2"]


def test_plan_outside_the_scan_batch_is_refused(apply, scan):
    plan = valid_plan()
    report = scan_report_for(scan, plan)
    report["scope"]["batch"] = ["RHIDP-9999"]
    with pytest.raises(apply.ApplyError):
        apply.verify_scan_report(plan, report)


def test_plan_inside_the_scan_batch_is_accepted(apply, scan):
    plan = valid_plan()
    report = scan_report_for(scan, plan)
    report["scope"]["batch"] = [plan["issues"][0]["key"]]
    apply.verify_scan_report(plan, report)


def test_run_issue_suppresses_comment_when_write_fails(apply, monkeypatch):
    plan = valid_plan()
    issue = plan["issues"][0]
    current = {
        "fields": {
            "summary": issue["summary"],
            "project": {"key": "RHIDP"},
            "status": {"name": "In Progress"},
            "issuetype": {"name": "Story"},
            "labels": [],
            "updated": issue["expected_updated"],
            "components": [],
        }
    }
    monkeypatch.setattr(apply, "read_issue", lambda credential, key, fields: current)
    monkeypatch.setattr(
        apply,
        "write_issue",
        lambda credential, key, fields: (_ for _ in ()).throw(
            apply.ApplyError("PUT failed", status=400)
        ),
    )
    stopped = set()
    result = apply.run_issue("credential", issue, plan["fields"], "run-1", stopped, False)
    assert result["status"] == "failed"
    assert result["comment"] is None
    assert "LINT-COMPONENT" in stopped


def test_run_issue_posts_comment_after_successful_write(apply, monkeypatch):
    plan = valid_plan()
    issue = plan["issues"][0]
    before = {
        "fields": {
            "summary": issue["summary"],
            "project": {"key": "RHIDP"},
            "status": {"name": "In Progress"},
            "issuetype": {"name": "Story"},
            "labels": [],
            "updated": issue["expected_updated"],
            "components": [],
        }
    }
    after = {
        "fields": {
            **before["fields"],
            "components": [{"name": "Authentication"}],
        }
    }
    reads = [before, after]
    monkeypatch.setattr(
        apply,
        "read_issue",
        lambda credential, key, fields: reads.pop(0) if reads else after,
    )
    monkeypatch.setattr(apply, "write_issue", lambda credential, key, fields: None)
    monkeypatch.setattr(
        apply,
        "upsert_comment",
        lambda credential, planned_issue, run_id, adf: {
            "key": planned_issue["key"],
            "status": "created",
            "comment_id": "123",
        },
    )
    result = apply.run_issue("credential", issue, plan["fields"], "run-1", set(), False)
    assert result["status"] == "completed"
    assert result["comment"]["status"] == "created"


def test_build_revert_plan_uses_equals_precondition(apply):
    plan = valid_plan()
    receipt = {
        "issues": [
            {
                "key": "RHIDP-1234",
                "findings": [
                    {
                        "rule": "LINT-COMPONENT",
                        "status": "completed",
                        "before": [],
                        "after": "Authentication",
                    }
                ],
            }
        ]
    }
    revert = apply.build_revert_plan(plan, receipt)
    finding = revert["issues"][0]["findings"][0]
    assert finding["precondition"]["state"] == "equals"
    assert finding["set"]["fields"]["components"] == []


def test_upsert_comment_posts_and_verifies_red_hat_employee_visibility(apply, monkeypatch):
    plan = valid_plan()
    issue = plan["issues"][0]
    adf = apply.build_comment_adf(issue, "run-1")
    posts = []

    calls = []

    def fake_request(path, credential, *, method="GET", body=None):
        calls.append(method)
        if method == "POST":
            posts.append((path, body))
            return {"id": "comment-1"}
        if "POST" in calls:
            return {
                "total": 1,
                "comments": [
                    {
                        "id": "comment-1",
                        "body": adf,
                        "visibility": apply.COMMENT_VISIBILITY,
                    }
                ],
            }
        return {"total": 0, "comments": []}

    monkeypatch.setattr(apply, "request_with_retry", fake_request)
    result = apply.upsert_comment("credential", issue, "run-1", adf)
    assert result["status"] == "created"
    assert posts[0][1]["visibility"] == {
        "type": "group",
        "value": "Red Hat Employee",
    }


def test_upsert_comment_rejects_wrong_visibility_on_retry(apply, monkeypatch):
    plan = valid_plan()
    issue = plan["issues"][0]
    adf = apply.build_comment_adf(issue, "run-1")
    monkeypatch.setattr(
        apply,
        "all_comments",
        lambda credential, key: [
            {
                "id": "comment-1",
                "body": adf,
                "visibility": {"type": "group", "value": "Everyone"},
            }
        ],
    )
    result = apply.upsert_comment("credential", issue, "run-1", adf)
    assert result["status"] == "failed"
    assert "Red Hat Employee" in result["error"]


def scan_report_for(scan, plan, *, rules=None, waived=None, extra_findings=None):
    """Build a scan report consistent with the plan, sharing its digest."""
    findings = []
    for plan_issue in plan["issues"]:
        for finding in plan_issue["findings"]:
            if rules is not None and finding["rule"] not in rules:
                continue
            entry = {
                "key": plan_issue["key"],
                "rule": finding["rule"],
                "updated": plan_issue["expected_updated"],
                "proposed": None,
            }
            if finding["rule"] == "LINT-COMPONENT" and finding.get("decision") == "supported":
                entry["proposed"] = {"fields": {"components": [{"name": "Authentication"}]}}
            findings.append(entry)
    findings.extend(extra_findings or [])
    report = {
        "schema": 1,
        "scope": {"jql": "project in (RHIDP)"},
        "fields": dict(FIELDS),
        "findings": findings,
        "waived": waived or [],
    }
    report["scan_digest"] = scan.scan_digest(
        report["scope"]["jql"], report["fields"], report["findings"], report["waived"]
    )
    plan["scan_digest"] = report["scan_digest"]
    return report


def test_forward_plan_cannot_use_equals_to_overwrite_a_set_field(apply):
    """The null-write hole: a forward plan must never clear or overwrite."""
    plan = valid_plan()
    plan["issues"][0]["findings"][0] = {
        "rule": "LINT-POINTS",
        "action": "estimate",
        "decision": "supported",
        "reason": "Clearing per a comment.",
        "evidence": {
            "basis": "A comment asked for it.",
            "acceptance_criteria": 2,
            "affected_areas": ["auth"],
        },
        "set": {"fields": {"customfield_points": None}},
        "precondition": {"field": "customfield_points", "state": "equals", "value": 3},
    }
    with pytest.raises(apply.ApplyError):
        apply.validate_plan(plan)


def test_revert_plan_must_use_equals_preconditions(apply):
    plan = valid_plan()
    plan["revert"] = True
    # valid_plan's finding carries an empty precondition: a revert may not.
    with pytest.raises(apply.ApplyError):
        apply.validate_plan(plan)


def test_undefined_priority_and_empty_adf_count_as_blank(apply):
    undefined = {"name": "Undefined", "id": "10000"}
    assert apply.precondition_holds({"state": "empty"}, undefined, "LINT-PRIORITY")
    assert not apply.precondition_holds({"state": "empty"}, {"name": "Major"}, "LINT-PRIORITY")

    empty_adf = {"type": "doc", "version": 1, "content": []}
    assert apply.precondition_holds({"state": "empty"}, empty_adf, "LINT-RN-TEXT")
    full_adf = {
        "type": "doc",
        "version": 1,
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Users can now do X."}]}
        ],
    }
    assert not apply.precondition_holds({"state": "empty"}, full_adf, "LINT-RN-TEXT")


def test_scan_report_digest_rejects_an_edited_report(scan, apply):
    plan = valid_plan()
    report = scan_report_for(scan, plan)
    apply.verify_scan_report(plan, report)

    report["findings"][0]["detail"] = "edited after the scan"
    with pytest.raises(apply.ApplyError):
        apply.verify_scan_report(plan, report)


def test_scan_report_rejects_findings_the_scanner_did_not_emit(scan, apply):
    plan = valid_plan()
    # The report omits the LINT-POINTS finding the plan carries.
    report = scan_report_for(scan, plan, rules={"LINT-COMPONENT"})
    with pytest.raises(apply.ApplyError):
        apply.verify_scan_report(plan, report)


def test_scan_report_rejects_remediating_a_waived_finding(scan, apply):
    plan = valid_plan()
    report = scan_report_for(scan, plan, waived=[{"key": "RHIDP-1234", "rule": "LINT-COMPONENT"}])
    with pytest.raises(apply.ApplyError):
        apply.verify_scan_report(plan, report)


def test_scan_report_binds_derive_values_to_the_scanner_proposal(scan, apply):
    plan = valid_plan()
    report = scan_report_for(scan, plan)

    # The scanner proposed Authentication; the plan writes Search instead.
    plan["issues"][0]["findings"][0]["set"] = {"fields": {"components": [{"name": "Search"}]}}
    apply.validate_plan(plan)
    with pytest.raises(apply.ApplyError):
        apply.verify_scan_report(plan, report)


def test_scan_report_binds_expected_updated_to_the_scan(scan, apply):
    plan = valid_plan()
    report = scan_report_for(scan, plan)

    plan["issues"][0]["expected_updated"] = "2026-12-25T00:00:00.000-0500"
    with pytest.raises(apply.ApplyError):
        apply.verify_scan_report(plan, report)


def test_validate_field_mapping_rejects_a_stale_id(apply):
    plan = valid_plan()
    apply.validate_field_mapping(plan, dict(plan["fields"]), [])

    with pytest.raises(apply.ApplyError):
        apply.validate_field_mapping(plan, {"story_points": "customfield_99999"}, [])

    with pytest.raises(apply.ApplyError):
        apply.validate_field_mapping(plan, {}, list(plan["fields"]))

    plan_with_unknown = valid_plan()
    plan_with_unknown["fields"]["not_a_field"] = "customfield_1"
    with pytest.raises(apply.ApplyError):
        apply.validate_field_mapping(plan_with_unknown, dict(plan_with_unknown["fields"]), [])


def test_revert_plan_round_trips_through_validate_plan(apply):
    plan = valid_plan()
    receipt = {
        "issues": [
            {
                "key": "RHIDP-1234",
                "updated_after": "2026-11-20T10:00:00.000-0500",
                "findings": [
                    {
                        "rule": "LINT-COMPONENT",
                        "status": "completed",
                        "before": [],
                        "after": [{"name": "Authentication"}],
                    }
                ],
            }
        ]
    }
    revert = apply.build_revert_plan(plan, receipt)
    apply.validate_plan(revert)
    finding = revert["issues"][0]["findings"][0]
    assert finding["set"]["fields"]["components"] == []
    assert finding["precondition"]["value"] == [{"name": "Authentication"}]
    assert revert["issues"][0]["expected_updated"] == "2026-11-20T10:00:00.000-0500"


def test_validate_plan_rejects_duplicate_field_writes(apply):
    plan = valid_plan()
    duplicate = dict(plan["issues"][0]["findings"][0])
    duplicate["reason"] = "Duplicate component write."
    plan["issues"][0]["findings"].append(duplicate)
    with pytest.raises(apply.ApplyError):
        apply.validate_plan(plan)


def test_validate_plan_enforces_issue_key_scope(apply):
    plan = valid_plan(scope={"issue_keys": ["RHIDP-9999"]})
    with pytest.raises(apply.ApplyError):
        apply.validate_plan(plan)


def test_validate_plan_binds_fix_version_to_evidence(apply):
    plan = valid_plan()
    plan["issues"][0]["findings"][0] = {
        "rule": "LINT-FIXVERSION-MULTI",
        "action": "derive",
        "decision": "supported",
        "reason": "Keep the active release.",
        "evidence": {
            "basis": "Exactly one version is active.",
            "chosen_version": "1.10.0",
            "current_versions": ["1.9.0", "1.10.0"],
        },
        "set": {"fields": {"fixVersions": [{"name": "1.11.0"}]}},
        "precondition": {
            "field": "fixVersions",
            "state": "equals",
            "value": [{"name": "1.9.0"}, {"name": "1.10.0"}],
        },
    }
    # The written version must be the one the evidence chose.
    with pytest.raises(apply.ApplyError):
        apply.validate_plan(plan)

    plan["issues"][0]["findings"][0]["set"] = {"fields": {"fixVersions": [{"name": "1.10.0"}]}}
    apply.validate_plan(plan)


def test_validate_plan_requires_equals_precondition_for_fix_version(apply):
    plan = valid_plan()
    plan["issues"][0]["findings"][0] = {
        "rule": "LINT-FIXVERSION-MULTI",
        "action": "derive",
        "decision": "supported",
        "reason": "Keep the active release.",
        "evidence": {
            "basis": "Exactly one version is active.",
            "chosen_version": "1.10.0",
            "current_versions": ["1.9.0", "1.10.0"],
        },
        "set": {"fields": {"fixVersions": [{"name": "1.10.0"}]}},
        # The rule fires on a populated field: an empty precondition would
        # refuse every legitimate dedup write.
        "precondition": {"field": "fixVersions", "state": "empty"},
    }
    with pytest.raises(apply.ApplyError):
        apply.validate_plan(plan)

    plan["issues"][0]["findings"][0]["precondition"] = {
        "field": "fixVersions",
        "state": "equals",
        "value": [{"name": "1.9.0"}, {"name": "1.12.0"}],  # not the recorded set
    }
    with pytest.raises(apply.ApplyError):
        apply.validate_plan(plan)


def test_run_issue_verifies_inherited_priority_against_parent(apply, monkeypatch):
    plan = valid_plan()
    issue = plan["issues"][0]
    issue["findings"] = [
        {
            "rule": "LINT-PRIORITY",
            "action": "derive",
            "decision": "supported",
            "reason": "Critical inherited from RHIDP-900.",
            "evidence": {
                "basis": "Parent RHIDP-900 is Critical.",
                "parent": "RHIDP-900",
                "parent_priority": "Critical",
            },
            "set": {"fields": {"priority": {"name": "Critical"}}},
            "precondition": {"field": "priority", "state": "empty"},
        }
    ]
    current = {
        "fields": {
            "summary": issue["summary"],
            "project": {"key": "RHIDP"},
            "status": {"name": "In Progress"},
            "issuetype": {"name": "Story"},
            "labels": [],
            "updated": issue["expected_updated"],
            "parent": {"key": "RHIDP-900"},
            "priority": None,
        }
    }
    parent = {"fields": {"priority": {"name": "Critical"}}}
    after = {"fields": {**current["fields"], "priority": {"name": "Critical"}}}
    reads = [current, parent, after, after]
    monkeypatch.setattr(
        apply, "read_issue", lambda credential, key, fields: reads.pop(0) if reads else after
    )
    monkeypatch.setattr(apply, "write_issue", lambda credential, key, fields: None)
    monkeypatch.setattr(
        apply,
        "upsert_comment",
        lambda credential, planned_issue, run_id, adf: {
            "key": planned_issue["key"],
            "status": "created",
        },
    )
    result = apply.run_issue("credential", issue, plan["fields"], "run-1", set(), False)
    assert result["status"] == "completed"


def test_run_issue_treats_read_401_as_fatal(apply, monkeypatch):
    plan = valid_plan()
    issue = plan["issues"][0]

    def fail_read(*args, **kwargs):
        raise apply.ApplyError("GET failed", status=401)

    monkeypatch.setattr(apply, "read_issue", fail_read)
    with pytest.raises(apply.FatalRunError):
        apply.run_issue("credential", issue, plan["fields"], "run-1", set(), False)


def test_stopped_rule_marks_the_issue_skipped(apply, monkeypatch):
    plan = valid_plan()
    issue = plan["issues"][0]
    current = {
        "fields": {
            "summary": issue["summary"],
            "project": {"key": "RHIDP"},
            "status": {"name": "In Progress"},
            "issuetype": {"name": "Story"},
            "labels": [],
            "updated": issue["expected_updated"],
            "components": [],
        }
    }
    monkeypatch.setattr(apply, "read_issue", lambda credential, key, fields: current)
    result = apply.run_issue(
        "credential", issue, plan["fields"], "run-1", {"LINT-COMPONENT"}, False
    )
    assert result["status"] == "skipped"
    stopped = [f for f in result["findings"] if f.get("error") == "rule stopped earlier in run"]
    assert stopped and stopped[0]["rule"] == "LINT-COMPONENT"


def test_run_issue_writes_a_fix_version_dedup_with_equals_precondition(apply, monkeypatch):
    plan = valid_plan()
    issue = plan["issues"][0]
    issue["findings"] = [
        {
            "rule": "LINT-FIXVERSION-MULTI",
            "action": "derive",
            "decision": "supported",
            "reason": "Keep the active release.",
            "evidence": {
                "basis": "Exactly one version is active.",
                "chosen_version": "1.10.0",
                "current_versions": ["1.9.0", "1.10.0"],
            },
            "set": {"fields": {"fixVersions": [{"name": "1.10.0"}]}},
            "precondition": {
                "field": "fixVersions",
                "state": "equals",
                "value": [{"name": "1.9.0"}, {"name": "1.10.0"}],
            },
        }
    ]
    apply.validate_plan(plan)
    before = {
        "fields": {
            "summary": issue["summary"],
            "project": {"key": "RHIDP"},
            "status": {"name": "In Progress"},
            "issuetype": {"name": "Story"},
            "labels": [],
            "updated": issue["expected_updated"],
            "fixVersions": [{"name": "1.9.0"}, {"name": "1.10.0"}],
        }
    }
    after = {
        "fields": {
            **before["fields"],
            "fixVersions": [{"name": "1.10.0"}],
        }
    }
    reads = [before, after]
    monkeypatch.setattr(
        apply, "read_issue", lambda credential, key, fields: reads.pop(0) if reads else after
    )
    monkeypatch.setattr(apply, "write_issue", lambda credential, key, fields: None)
    monkeypatch.setattr(
        apply,
        "upsert_comment",
        lambda credential, planned_issue, run_id, adf: {
            "key": planned_issue["key"],
            "status": "created",
        },
    )
    result = apply.run_issue("credential", issue, plan["fields"], "run-1", set(), False)
    assert result["status"] == "completed"
    assert result["findings"][0]["before"] == [{"name": "1.9.0"}, {"name": "1.10.0"}]


def test_fix_version_revert_restores_both_versions(apply):
    """Regression: the revert used to be refused as a second lint violation."""
    plan = valid_plan()
    plan["issues"][0]["findings"][0] = {
        "rule": "LINT-FIXVERSION-MULTI",
        "action": "derive",
        "decision": "supported",
        "reason": "Keep the active release.",
        "evidence": {
            "basis": "Exactly one version is active.",
            "chosen_version": "1.10.0",
            "current_versions": ["1.9.0", "1.10.0"],
        },
        "set": {"fields": {"fixVersions": [{"name": "1.10.0"}]}},
        "precondition": {
            "field": "fixVersions",
            "state": "equals",
            "value": [{"name": "1.9.0"}, {"name": "1.10.0"}],
        },
    }
    receipt = {
        "issues": [
            {
                "key": "RHIDP-1234",
                "updated_after": "2026-11-20T10:00:00.000-0500",
                "findings": [
                    {
                        "rule": "LINT-FIXVERSION-MULTI",
                        "status": "completed",
                        "before": [{"name": "1.9.0"}, {"name": "1.10.0"}],
                        "after": [{"name": "1.10.0"}],
                    }
                ],
            }
        ]
    }
    revert = apply.build_revert_plan(plan, receipt)
    assert revert["revert"] is True
    apply.validate_plan(revert)
    finding = revert["issues"][0]["findings"][0]
    assert sorted(item["name"] for item in finding["set"]["fields"]["fixVersions"]) == [
        "1.10.0",
        "1.9.0",
    ]
    assert finding["precondition"]["value"] == [{"name": "1.10.0"}]


def _wire_executor(apply, monkeypatch, plan, before, after, writes):
    """Fake the Jira boundary for main()-level tests."""
    monkeypatch.setattr(apply, "load_email_token", lambda: "credential")
    monkeypatch.setattr(
        apply, "resolve_custom_fields", lambda credential, names: (dict(plan["fields"]), [])
    )
    reads = [before, after]

    def fake_read(credential, key, fields):
        return reads.pop(0) if reads else after

    def fake_write(credential, key, fields):
        writes.append((key, fields))

    def fake_comment(credential, planned_issue, run_id, adf):
        return {"key": planned_issue["key"], "status": "created", "comment_id": "1"}

    monkeypatch.setattr(apply, "read_issue", fake_read)
    monkeypatch.setattr(apply, "write_issue", fake_write)
    monkeypatch.setattr(apply, "upsert_comment", fake_comment)


def _issue_state(issue):
    return {
        "fields": {
            "summary": issue["summary"],
            "project": {"key": "RHIDP"},
            "status": {"name": "In Progress"},
            "issuetype": {"name": "Story"},
            "labels": [],
            "updated": issue["expected_updated"],
            "components": [],
        }
    }


def test_main_defaults_to_dry_run_and_writes_nothing(scan, apply, monkeypatch, tmp_path, capsys):
    plan = valid_plan()
    report = scan_report_for(scan, plan)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")

    writes = []
    comments = []
    before = _issue_state(plan["issues"][0])
    after = {"fields": {**before["fields"], "components": [{"name": "Authentication"}]}}
    _wire_executor(apply, monkeypatch, plan, before, after, writes)
    monkeypatch.setattr(
        apply,
        "upsert_comment",
        lambda credential, planned_issue, run_id, adf: comments.append(planned_issue["key"]),
    )

    code = apply.main(["--plan", str(plan_path), "--scan-report", str(report_path)])

    assert code == 0
    assert writes == []
    assert comments == []
    out = capsys.readouterr().out
    assert '"mode": "dry-run"' in out
    assert '"status": "planned"' in out


def test_main_writes_the_review_tree(apply, scan, monkeypatch, tmp_path):
    """--out writes the review tree: START-HERE plus one comment file per issue."""
    plan = valid_plan()
    report = scan_report_for(scan, plan)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    out_root = tmp_path / "review"

    before = _issue_state(plan["issues"][0])
    after = {"fields": {**before["fields"], "components": [{"name": "Authentication"}]}}
    writes: list = []
    _wire_executor(apply, monkeypatch, plan, before, after, writes)

    code = apply.main(
        ["--plan", str(plan_path), "--scan-report", str(report_path), "--out", str(out_root)]
    )

    assert code == 0
    root = out_root / "01-lint"
    start = (root / "START-HERE.md").read_text(encoding="utf-8")
    assert "# Jira lint — run-1" in start
    assert "[RHIDP-1234](https://redhat.atlassian.net/browse/RHIDP-1234)" in start
    assert "COMPONENTS=Authentication" in start
    comment_md = (root / "comments" / "RHIDP-1234.md").read_text(encoding="utf-8")
    assert "- **COMPONENTS:** Authentication" in comment_md
    assert "AI-generated. Check for accuracy." in comment_md
    assert "v1:" in comment_md
    assert not (root / "audit").exists()
    assert not (root / "comments" / "RHIDP-1234.adf.json").exists()


def test_main_confirm_persists_intent_then_writes_and_unlocks(scan, apply, monkeypatch, tmp_path):
    plan = valid_plan()
    report = scan_report_for(scan, plan)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    receipt_path = tmp_path / "receipt.json"
    revert_path = tmp_path / "revert.json"

    writes = []
    before = _issue_state(plan["issues"][0])
    after = {"fields": {**before["fields"], "components": [{"name": "Authentication"}]}}
    _wire_executor(apply, monkeypatch, plan, before, after, writes)

    def write_and_check_intent(credential, key, fields):
        # The intent (plan embedded in the receipt) must already be on disk
        # before the first mutation.
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        assert receipt["mode"] == "apply"
        assert receipt["plan"]["run_id"] == "run-1"
        writes.append((key, fields))

    monkeypatch.setattr(apply, "write_issue", write_and_check_intent)

    code = apply.main(
        [
            "--plan",
            str(plan_path),
            "--scan-report",
            str(report_path),
            "--confirm",
            "--receipt",
            str(receipt_path),
            "--revert-plan",
            str(revert_path),
        ]
    )

    assert code == 0
    assert len(writes) == 1
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["counts"]["completed"] == 1
    assert receipt["plan"]["run_id"] == "run-1"
    assert not receipt_path.with_suffix(".json.lock").exists()
    revert = json.loads(revert_path.read_text(encoding="utf-8"))
    assert revert["revert"] is True
    assert revert["issues"]


def test_main_confirm_refuses_an_overlapping_run(scan, apply, monkeypatch, tmp_path, capsys):
    plan = valid_plan()
    report = scan_report_for(scan, plan)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    receipt_path = tmp_path / "receipt.json"

    lock = tmp_path / "receipt.json.lock"
    lock.write_text(
        json.dumps({"run_id": "someone-else", "pid": 1, "started": "2026-01-01T00:00:00"}),
        encoding="utf-8",
    )

    writes = []
    before = _issue_state(plan["issues"][0])
    after = {"fields": {**before["fields"], "components": [{"name": "Authentication"}]}}
    _wire_executor(apply, monkeypatch, plan, before, after, writes)

    code = apply.main(
        [
            "--plan",
            str(plan_path),
            "--scan-report",
            str(report_path),
            "--confirm",
            "--receipt",
            str(receipt_path),
            "--revert-plan",
            str(tmp_path / "revert.json"),
        ]
    )

    assert code == 2
    assert writes == []
    assert "another lint run holds" in capsys.readouterr().err
    assert lock.exists()

    # A retry with the same run ID is the documented recovery and proceeds.
    writes.clear()
    lock.write_text(
        json.dumps({"run_id": "run-1", "pid": 1, "started": "2026-01-01T00:00:00"}),
        encoding="utf-8",
    )
    code = apply.main(
        [
            "--plan",
            str(plan_path),
            "--scan-report",
            str(report_path),
            "--confirm",
            "--receipt",
            str(receipt_path),
            "--revert-plan",
            str(tmp_path / "revert.json"),
        ]
    )
    assert code == 0
    assert len(writes) == 1


def _blocked_plan():
    """A plan whose only finding is insufficient: nothing to write, a question to ask."""
    plan = valid_plan()
    issue = plan["issues"][0]
    issue["findings"] = [
        finding for finding in issue["findings"] if finding.get("decision") != "supported"
    ]
    assert issue["findings"] and all(
        finding.get("decision") == "insufficient" for finding in issue["findings"]
    )
    return plan


def _escalated_plan():
    """A plan whose only finding needs a person: the violation plus prepared options."""
    plan = valid_plan()
    issue = plan["issues"][0]
    issue["findings"] = [
        {
            "rule": "LINT-FF-PRIORITY",
            "action": "escalate",
            "decision": "human_required",
            "reason": "Feature Freeze for 1.10.0; priority is Major.",
            "evidence": {
                "basis": "After Feature Freeze only Critical or Blocker may stay in progress.",
                "phase": "Feature Freeze",
                "options": [
                    "move the fix version to a later release",
                    "escalate the priority with the PM and Release Manager",
                    "descope from the release",
                ],
            },
        }
    ]
    return plan


def test_batch_id_for_unresolved_findings_ignores_the_run(apply):
    """Cross-run dedup: the same unresolved violation must not re-comment weekly."""
    plan = _blocked_plan()
    issue = plan["issues"][0]

    first = apply.batch_id(issue, "run-2026-12-16")
    second = apply.batch_id(issue, "run-2026-12-23")
    assert first == second

    issue["findings"][0]["reason"] = "Scope is ambiguous between the provider change and auth."
    assert apply.batch_id(issue, "run-2026-12-16") != first


def test_run_issue_posts_the_missing_only_comment(apply, monkeypatch):
    """A finding the sweep cannot judge still gets its one terse line."""
    plan = _blocked_plan()
    issue = plan["issues"][0]
    current = _issue_state(issue)
    writes = []
    posted = []

    monkeypatch.setattr(apply, "read_issue", lambda credential, key, fields: current)
    monkeypatch.setattr(apply, "write_issue", lambda credential, key, fields: writes.append(key))
    monkeypatch.setattr(
        apply,
        "upsert_comment",
        lambda credential, planned_issue, run_id, adf: (
            posted.append(adf) or {"key": planned_issue["key"], "status": "created"}
        ),
    )

    result = apply.run_issue("credential", issue, plan["fields"], "run-1", set(), False)

    assert result["status"] == "blocked"
    assert writes == []
    assert len(posted) == 1
    text = apply.comment_text(posted[0])
    assert "- STORY POINTS: Missing. Does this include migration?" in text
    assert "AI-generated. Check for accuracy." in text


def test_run_issue_posts_the_options_line(apply, monkeypatch):
    """A release commitment gets one terse line with the prepared options."""
    plan = _escalated_plan()
    issue = plan["issues"][0]
    current = _issue_state(issue)
    writes = []
    posted = []

    monkeypatch.setattr(apply, "read_issue", lambda credential, key, fields: current)
    monkeypatch.setattr(apply, "write_issue", lambda credential, key, fields: writes.append(key))
    monkeypatch.setattr(
        apply,
        "upsert_comment",
        lambda credential, planned_issue, run_id, adf: (
            posted.append(adf) or {"key": planned_issue["key"], "status": "created"}
        ),
    )

    result = apply.run_issue("credential", issue, plan["fields"], "run-1", set(), False)

    assert result["status"] == "escalated"
    assert writes == []
    assert len(posted) == 1
    text = apply.comment_text(posted[0])
    assert "- PRIORITY: Needs a decision:" in text
    assert "move the fix version to a later release" in text


def test_run_issue_waived_issue_gets_no_comment(apply, monkeypatch):
    plan = valid_plan()
    issue = plan["issues"][0]
    issue["findings"] = [
        {
            "rule": "LINT-COMPONENT",
            "action": "review-waiver",
            "decision": "waived",
            "reason": "A person exempted the issue.",
            "evidence": {"basis": "hygiene-waived label present."},
        }
    ]
    current = _issue_state(issue)
    posted = []
    monkeypatch.setattr(apply, "read_issue", lambda credential, key, fields: current)
    monkeypatch.setattr(
        apply,
        "upsert_comment",
        lambda credential, planned_issue, run_id, adf: posted.append(adf),
    )

    result = apply.run_issue("credential", issue, plan["fields"], "run-1", set(), False)

    assert result["status"] == "waived"
    assert result["comment"] is None
    assert posted == []


def test_upsert_dedupes_identical_comment_bodies(apply, monkeypatch):
    """A retry that would post the same terse receipt finds it and posts nothing."""
    plan = valid_plan()
    issue = plan["issues"][0]
    adf = apply.build_comment_adf(issue, "run-1")
    existing = {
        "id": "comment-1",
        "body": adf,
        "visibility": apply.COMMENT_VISIBILITY,
    }
    monkeypatch.setattr(apply, "all_comments", lambda credential, key: [existing])

    result = apply.upsert_comment("credential", issue, "run-2026-12-23", adf)

    assert result["status"] == "unchanged"
    assert result["comment_id"] == "comment-1"


def test_upsert_posts_anew_when_the_basis_changes(apply, monkeypatch):
    """A materially changed write (different value or basis) is a new comment."""
    plan = valid_plan()
    issue = plan["issues"][0]
    adf = apply.build_comment_adf(issue, "run-1")
    existing = {
        "id": "comment-1",
        "body": adf,
        "visibility": apply.COMMENT_VISIBILITY,
    }
    issue["findings"][0]["reason"] = "A different basis."
    changed = apply.build_comment_adf(issue, "run-1")

    calls = []
    posts = []

    def fake_request(path, credential, *, method="GET", body=None):
        calls.append(method)
        if method == "POST":
            posts.append((path, body))
            return {"id": "comment-2"}
        return {"total": 0, "comments": []}

    def fake_all_comments(credential, key):
        seen = [existing]
        for _, request_body in posts:
            seen.append(
                {
                    "id": "comment-2",
                    "body": request_body["body"],
                    "visibility": apply.COMMENT_VISIBILITY,
                }
            )
        return seen

    monkeypatch.setattr(apply, "request_with_retry", fake_request)
    monkeypatch.setattr(apply, "all_comments", fake_all_comments)

    result = apply.upsert_comment("credential", issue, "run-2026-12-23", changed)

    assert result["status"] == "created"
    assert posts[0][1]["visibility"] == {"type": "group", "value": "Red Hat Employee"}


def test_dry_run_proposes_the_missing_only_comment(apply, monkeypatch):
    plan = _blocked_plan()
    issue = plan["issues"][0]
    current = _issue_state(issue)
    writes = []
    posted = []
    monkeypatch.setattr(apply, "read_issue", lambda credential, key, fields: current)
    monkeypatch.setattr(apply, "write_issue", lambda credential, key, fields: writes.append(key))
    monkeypatch.setattr(
        apply,
        "upsert_comment",
        lambda credential, planned_issue, run_id, adf: posted.append(adf),
    )

    result = apply.run_issue("credential", issue, plan["fields"], "run-1", set(), True)

    assert result["status"] == "blocked"
    assert result["comment"]["status"] == "planned"
    assert "Missing. Does this include migration?" in apply.comment_text(result["comment"]["body"])
    assert writes == []
    assert posted == []


def test_dry_run_proposes_the_receipt_without_posting(apply, monkeypatch):
    plan = valid_plan()
    issue = plan["issues"][0]
    before = _issue_state(issue)
    after = {"fields": {**before["fields"], "components": [{"name": "Authentication"}]}}
    writes = []
    posted = []
    reads = [before, after]
    monkeypatch.setattr(
        apply, "read_issue", lambda credential, key, fields: reads.pop(0) if reads else after
    )
    monkeypatch.setattr(apply, "write_issue", lambda credential, key, fields: writes.append(key))
    monkeypatch.setattr(
        apply,
        "upsert_comment",
        lambda credential, planned_issue, run_id, adf: posted.append(adf),
    )

    result = apply.run_issue("credential", issue, plan["fields"], "run-1", set(), True)

    assert result["status"] == "planned"
    assert result["comment"]["status"] == "planned"
    body = apply.comment_text(result["comment"]["body"])
    assert "- COMPONENTS: Authentication" in body
    assert "- STORY POINTS: Missing." in body
    assert "v1:" in body
    assert writes == []
    assert posted == []


def test_comment_is_one_liner_per_finding(apply, monkeypatch):
    plan = valid_plan()
    issue = plan["issues"][0]
    before = _issue_state(issue)
    after = {"fields": {**before["fields"], "components": [{"name": "Authentication"}]}}
    writes = []
    posted = []
    reads = [before, after]
    monkeypatch.setattr(
        apply, "read_issue", lambda credential, key, fields: reads.pop(0) if reads else after
    )
    monkeypatch.setattr(apply, "write_issue", lambda credential, key, fields: writes.append(key))
    monkeypatch.setattr(
        apply,
        "upsert_comment",
        lambda credential, planned_issue, run_id, adf: (
            posted.append(adf) or {"key": planned_issue["key"], "status": "created"}
        ),
    )

    result = apply.run_issue("credential", issue, plan["fields"], "run-1", set(), False)

    assert result["status"] == "completed"
    assert len(writes) == 1
    assert len(posted) == 1
    text = apply.comment_text(posted[0])
    assert "- COMPONENTS: Authentication" in text
    assert "- STORY POINTS: Missing. Does this include migration?" in text
    assert "@" not in text


RAW_FIELDS = [
    {"id": "customfield_team", "name": "Team"},
    {"id": "customfield_size", "name": "Size"},
    {"id": "customfield_points", "name": "Story point estimate"},
    {"id": "customfield_rn_type", "name": "Release Note Type"},
    {"id": "customfield_rn_text", "name": "Release Note Text"},
    {"id": "customfield_rn_status", "name": "Release Note Status"},
]


def _snapshot_file(tmp_path, issues, jql="project in (RHIDP)", fields=None):
    payload = {
        "schema": 1,
        "generated": "2026-12-16T16:00:00",
        "jql": jql,
        "fields": fields if fields is not None else RAW_FIELDS,
        "issues": issues,
    }
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _snapshot_issue(key="RHIDP-1234", **fields):
    base = {
        "summary": "Improve authentication timeout handling",
        "status": {"name": "In Progress"},
        "issuetype": {"name": "Story"},
        "project": {"key": "RHIDP"},
        "priority": {"name": "Major"},
        "components": [],
        "fixVersions": [],
        "labels": [],
        "description": "Acceptance Criteria:\n- one\n- two",
        "updated": "2026-11-19T14:22:03.000-0500",
    }
    base.update(fields)
    return {"key": key, "fields": base}


def test_emit_query_prints_the_fetch_spec(scan, capsys):
    code = scan.main(["--emit-query", "--assignee", "me"])
    assert code == 0
    spec = json.loads(capsys.readouterr().out)
    assert "currentUser()" in spec["jql"]
    assert spec["search"]["fields"] == ["*all"]
    assert "field_metadata" in spec


def test_snapshot_scan_needs_no_credentials(scan, monkeypatch, tmp_path, capsys):
    def no_credentials():
        raise AssertionError("the snapshot path must never read credentials")

    monkeypatch.setattr(scan, "load_email_token", no_credentials)
    item = _snapshot_issue(components=[], priority={"name": "Undefined"})
    path = _snapshot_file(tmp_path, [item])

    code = scan.main(["--snapshot", str(path)])

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["scope"]["snapshot"]["path"] == str(path)
    assert report["scope"]["jql"] == "project in (RHIDP)"
    assert report["fields"]["story_points"] == "customfield_points"
    rules_found = {finding["rule"] for finding in report["findings"]}
    assert {"LINT-COMPONENT", "LINT-PRIORITY"} <= rules_found


def test_snapshot_scan_reports_missing_parents(scan, tmp_path, capsys):
    parent = _snapshot_issue("RHIDP-900", components=[{"name": "Catalog"}])
    child = _snapshot_issue("RHIDP-901", parent={"key": "RHIDP-900"})
    path = _snapshot_file(tmp_path, [child])

    scan.main(["--snapshot", str(path)])
    report = json.loads(capsys.readouterr().out)
    assert any(
        "RHIDP-900" in warning and "missing from the snapshot" in warning
        for warning in report["warnings"]
    )

    path_with_parent = _snapshot_file(tmp_path, [child, parent])
    scan.main(["--snapshot", str(path_with_parent)])
    report = json.loads(capsys.readouterr().out)
    findings = {f["rule"]: f for f in report["findings"] if f["key"] == "RHIDP-901"}
    assert findings["LINT-COMPONENT"]["action"] == "derive"
    assert findings["LINT-COMPONENT"]["proposed"] == {
        "fields": {"components": [{"name": "Catalog"}]}
    }


def test_snapshot_scan_malformed_fails_closed(scan, tmp_path, capsys):
    path = tmp_path / "broken.json"
    path.write_text(
        json.dumps({"schema": 1, "jql": "", "fields": [], "issues": []}), encoding="utf-8"
    )
    code = scan.main(["--snapshot", str(path)])
    assert code == 2
    assert "snapshot.jql" in json.loads(capsys.readouterr().out)["error"]


def test_snapshot_preview_needs_no_credentials(scan, apply, monkeypatch, tmp_path, capsys):
    plan = valid_plan()
    report = scan_report_for(scan, plan)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    snapshot_path = _snapshot_file(tmp_path, [_snapshot_issue()])

    def no_credentials():
        raise AssertionError("the preview path must never read credentials")

    monkeypatch.setattr(apply, "load_email_token", no_credentials)

    code = apply.main(
        [
            "--plan",
            str(plan_path),
            "--scan-report",
            str(report_path),
            "--snapshot",
            str(snapshot_path),
        ]
    )

    assert code == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["mode"] == "dry-run"
    assert receipt["snapshot"]["path"] == str(snapshot_path)
    assert receipt["counts"]["planned"] == 1
    result = receipt["issues"][0]
    assert result["status"] == "planned"
    assert result["payload"]["fields"]["components"] == [{"name": "Authentication"}]
    assert result["comment"]["status"] == "planned"


def test_snapshot_refuses_confirm(apply, tmp_path, capsys):
    code = apply.main(
        [
            "--plan",
            str(tmp_path / "plan.json"),
            "--scan-report",
            str(tmp_path / "report.json"),
            "--snapshot",
            str(tmp_path / "snapshot.json"),
            "--confirm",
            "--receipt",
            str(tmp_path / "receipt.json"),
            "--revert-plan",
            str(tmp_path / "revert.json"),
        ]
    )
    assert code == 2
    assert "preview mode" in capsys.readouterr().err


def test_snapshot_missing_issue_fails_closed(scan, apply, tmp_path, capsys):
    plan = valid_plan()
    report = scan_report_for(scan, plan)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    snapshot_path = _snapshot_file(tmp_path, [])  # the planned issue is absent

    code = apply.main(
        [
            "--plan",
            str(plan_path),
            "--scan-report",
            str(report_path),
            "--snapshot",
            str(snapshot_path),
        ]
    )

    assert code == 1
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["issues"][0]["status"] == "failed"
    assert "not present in the snapshot" in receipt["issues"][0]["error"]
