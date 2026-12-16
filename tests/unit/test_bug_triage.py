"""Behavior tests for the RHDH aged-bug triage skill."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SKILL_ROOT = PROJECT_ROOT / "skills" / "jira" / "rhdh-bug-triage"
SCRIPTS = SKILL_ROOT / "scripts"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "bug_triage"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from bugtriage import cli  # noqa: E402
from bugtriage.collect import CollectConfig, collect  # noqa: E402
from bugtriage.duplicates import (  # noqa: E402
    DUPLICATE_CLOSE_THRESHOLD,
    distinctive_phrases,
    rank_candidates,
    score_candidate,
)
from bugtriage.evaluate import evaluate, load_truth, render_evaluation  # noqa: E402
from bugtriage.forge import (  # noqa: E402
    collect_for_ticket,
    load_cache,
    lookup_pr,
    normalize_pr,
)
from bugtriage.jira import JiraAdapterError, parse_acli_json, search_acli  # noqa: E402
from bugtriage.model import (  # noqa: E402
    Link,
    Ticket,
    age_days,
    load_export,
    normalize_issue,
    parse_datetime,
)
from bugtriage.policy import (  # noqa: E402
    Assessment,
    Evidence,
    Packet,
    load_assessment,
    verify_packet,
)
from bugtriage.policy import evaluate as evaluate_packet  # noqa: E402
from bugtriage.report import (  # noqa: E402
    render_manifest,
    render_report,
)
from bugtriage.run import (  # noqa: E402
    RunConfig,
    RunError,
    build_sample_manifest,
    run,
)
from bugtriage.selection import Control, SelectionConfig, select_sample  # noqa: E402

AS_OF = datetime(2026, 11, 9, tzinfo=timezone.utc)
CURRENT_RELEASE = "2.1.0"
RELEASE_EVIDENCE = (
    "https://docs.redhat.com/en/documentation/red_hat_developer_hub/2.1/html/release_notes/"
)


def fixture_tickets():
    return load_export(str(FIXTURES / "issues.json"))


def by_key():
    return {ticket.key: ticket for ticket in fixture_tickets()}


def assessment_directory(tmp_path):
    directory = tmp_path / "complete-assessments"
    directory.mkdir()
    for ticket in fixture_tickets():
        source = FIXTURES / "assessments" / f"{ticket.key}.json"
        document = (
            json.loads(source.read_text())
            if source.exists()
            else {"key": ticket.key, "verdict": "unclear", "evidence": []}
        )
        (directory / f"{ticket.key}.json").write_text(json.dumps(document))
    return str(directory)


def assert_unclear_draft(packet):
    assert packet.verdict == "unclear"
    assert packet.action == "comment_only"
    assert "Verdict: unclear" in packet.proposed_comment
    assert "Recommended next step:" in packet.proposed_comment
    assert packet.recommended_step
    assert "close " not in packet.recommended_step.lower()
    assert "\nProof:" not in packet.proposed_comment


def sample_manifest(tmp_path: Path, size: int = 5) -> Path:
    tickets = fixture_tickets()
    config = SelectionConfig(
        current_release=CURRENT_RELEASE,
        size=size,
        aged_days=90,
        seed=18094,
        controls=[
            Control(key="RHDHBUGS-1009", label="still-valid"),
            Control(key="RHDHBUGS-1010", label="duplicate"),
        ],
    )
    manifest = build_sample_manifest(tickets, config, AS_OF, "project = RHDHBUGS")
    path = tmp_path / "sample.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


class TestNormalization:
    def test_rest_and_flat_shapes_normalize(self):
        tickets = by_key()
        assert len(tickets) == 12
        assert tickets["RHDHBUGS-1002"].description.startswith("Same failure")
        assert tickets["RHDHBUGS-1011"].team == "RHDH Plugins"
        assert tickets["RHDHBUGS-1011"].components == ["Build"]

    def test_customer_signals_cover_label_link_and_field(self):
        tickets = by_key()
        assert "label:RHDH-Customer" in tickets["RHDHBUGS-1003"].customer_signals
        assert any(
            signal.startswith("link:Related:RHDHSUPP-456")
            for signal in tickets["RHDHBUGS-1004"].customer_signals
        )
        assert "field:Customer Name" in tickets["RHDHBUGS-1005"].customer_signals
        assert tickets["RHDHBUGS-1001"].customer_signals == []

    def test_done_and_pr_extraction(self):
        tickets = by_key()
        assert tickets["RHDHBUGS-1012"].is_done
        assert not tickets["RHDHBUGS-1001"].is_done
        assert tickets["RHDHBUGS-1006"].pr_urls == [
            "https://github.com/redhat-developer/rhdh/pull/999"
        ]

    def test_duplicate_link_parsed_with_direction(self):
        links = by_key()["RHDHBUGS-1010"].links
        assert any(link.type == "Duplicate" and link.key == "RHDHBUGS-1009" for link in links)

    def test_flat_mcp_shape_with_comments_and_underscore_links(self):
        ticket = normalize_issue(
            {
                "key": "RHDHBUGS-9001",
                "summary": "Flat record",
                "status": {"name": "Backlog", "category": "To Do"},
                "issue_type": {"name": "Bug"},
                "customfield_10001": {"value": {"name": "RHDH Install"}},
                "comments": [
                    {
                        "author": {"display_name": "Reviewer"},
                        "body": "Still reproducible on 2.1.0.",
                        "created": "2026-01-01T00:00:00.000+0000",
                    }
                ],
                "issuelinks": [
                    {
                        "type": {"name": "Duplicate"},
                        "outward_issue": {
                            "key": "RHDHBUGS-9000",
                            "fields": {"summary": "Original", "status": {"name": "New"}},
                        },
                    }
                ],
            }
        )
        assert ticket.team == "RHDH Install"
        assert ticket.comments[0].author == "Reviewer"
        assert ticket.links[0].key == "RHDHBUGS-9000"
        assert ticket.links[0].type == "Duplicate"

    def test_atlassian_teams_field_shape_parses_as_set(self):
        ticket = normalize_issue(
            {
                "key": "RHDHBUGS-9002",
                "summary": "Directory team field",
                "fields": {
                    "summary": "Directory team field",
                    "status": {"name": "New"},
                    "issuetype": {"name": "Bug"},
                    "customfield_10001": {
                        "avatarUrl": "https://example.invalid/avatar.svg",
                        "id": "ec74d716-af36-4b3c-950f-f79213d08f71-4087",
                        "isShared": True,
                        "isVerified": False,
                        "isVisible": True,
                        "name": "RHDH Install",
                        "title": "RHDH Install",
                    },
                },
            }
        )
        assert ticket.team == "RHDH Install"

    def test_team_field_with_only_title_still_parses(self):
        ticket = normalize_issue(
            {
                "key": "RHDHBUGS-9003",
                "summary": "Title-only team field",
                "status": {"name": "New"},
                "issue_type": {"name": "Bug"},
                "customfield_10001": {"id": "team-id", "title": "RHDH Install"},
            }
        )
        assert ticket.team == "RHDH Install"

    def test_jira_plus_offset_parses(self):
        parsed = parse_datetime("2023-12-01T10:00:00.000+0000")
        assert parsed is not None
        assert parsed.year == 2023

    def test_age_days_is_deterministic_with_as_of(self):
        assert age_days("2023-12-01T10:00:00.000+0000", AS_OF) == 1073


class TestSelection:
    def test_customer_and_young_are_included_but_done_is_excluded(self):
        tickets = fixture_tickets()
        selected, excluded, eligible = select_sample(
            tickets,
            SelectionConfig(current_release=CURRENT_RELEASE, size=20, aged_days=90, seed=18094),
            AS_OF,
        )
        keys = {item.ticket.key for item in selected}
        assert "RHDHBUGS-1003" in keys
        assert "RHDHBUGS-1004" in keys
        assert "RHDHBUGS-1005" in keys
        assert "RHDHBUGS-1008" in keys
        assert "RHDHBUGS-1012" not in keys
        assert eligible >= len(selected)
        reasons = {item["key"]: item["reason"] for item in excluded}
        assert "RHDHBUGS-1003" not in reasons
        assert "RHDHBUGS-1008" not in reasons

    def test_oldest_first_selection_is_stable(self):
        tickets = fixture_tickets()
        first, _, _ = select_sample(
            tickets,
            SelectionConfig(current_release=CURRENT_RELEASE, size=5, aged_days=90, seed=18094),
            AS_OF,
        )
        second, _, _ = select_sample(
            tickets,
            SelectionConfig(current_release=CURRENT_RELEASE, size=5, aged_days=90, seed=18094),
            AS_OF,
        )
        assert [item.ticket.key for item in first] == [item.ticket.key for item in second]

    def test_controls_are_appended_and_flagged(self):
        selected, _, _ = select_sample(
            fixture_tickets(),
            SelectionConfig(
                current_release=CURRENT_RELEASE,
                size=3,
                aged_days=90,
                seed=18094,
                controls=[
                    Control(key="RHDHBUGS-1009", label="still-valid"),
                    Control(key="RHDHBUGS-1010", label="duplicate"),
                ],
            ),
            AS_OF,
        )
        controls = [item for item in selected if item.kind == "control"]
        assert {item.ticket.key for item in controls} == {"RHDHBUGS-1009", "RHDHBUGS-1010"}
        assert {item.control_label for item in controls} == {"still-valid", "duplicate"}

    def test_done_control_is_refused_with_an_explicit_exclusion(self):
        selected, excluded, _ = select_sample(
            fixture_tickets(),
            SelectionConfig(
                current_release=CURRENT_RELEASE,
                size=1,
                aged_days=90,
                seed=18094,
                controls=[Control(key="RHDHBUGS-1012", label="done-control")],
            ),
            AS_OF,
        )
        controls = [item for item in selected if item.kind == "control"]
        assert controls == []
        assert next(
            item["reason"] for item in excluded if item["key"] == "RHDHBUGS-1012"
        ).startswith("control is done")

    def test_customer_control_is_included(self):
        selected, excluded, _ = select_sample(
            fixture_tickets(),
            SelectionConfig(
                current_release=CURRENT_RELEASE,
                size=1,
                aged_days=90,
                seed=18094,
                controls=[Control(key="RHDHBUGS-1003", label="customer")],
            ),
            AS_OF,
        )
        assert any(item.ticket.key == "RHDHBUGS-1003" for item in selected)
        assert all(item["key"] != "RHDHBUGS-1003" for item in excluded)


class TestDuplicates:
    def test_duplicate_pair_ranks_in_top_candidates(self):
        tickets = by_key()
        candidates = rank_candidates(tickets["RHDHBUGS-1001"], tickets.values(), limit=3)
        keys = [candidate.key for candidate in candidates]
        assert "RHDHBUGS-1002" in keys
        assert candidates[0].score >= 0.70

    def test_explicit_duplicate_link_is_explained(self):
        tickets = by_key()
        candidate = score_candidate(tickets["RHDHBUGS-1010"], tickets["RHDHBUGS-1009"])
        assert any("outward Duplicate link" in reason for reason in candidate.reasons)
        assert candidate.score > 0.70

    def test_identical_tickets_score_near_one(self):
        ticket = Ticket(
            key="RHDHBUGS-1",
            summary="Helm install fails with release not found",
            description="Error: release: not found",
            team="RHDH Install",
            components=["Helm Chart"],
        )
        same = Ticket(
            key="RHDHBUGS-2",
            summary="Helm install fails with release not found",
            description="Error: release: not found",
            team="RHDH Install",
            components=["Helm Chart"],
        )
        assert score_candidate(ticket, same).score >= 0.95
        assert score_candidate(ticket, same).score >= DUPLICATE_CLOSE_THRESHOLD

    def test_distinctive_phrases_prefer_error_text(self):
        phrases = distinctive_phrases(by_key()["RHDHBUGS-1001"])
        assert phrases
        assert any("release" in phrase.lower() for phrase in phrases)

    def test_reverse_duplicate_link_cannot_reach_the_close_floor(self):
        tickets = by_key()
        candidate = score_candidate(tickets["RHDHBUGS-1009"], tickets["RHDHBUGS-1010"])
        assert candidate.score < DUPLICATE_CLOSE_THRESHOLD
        assert "candidate duplicates this ticket" in candidate.reasons

    def test_candidate_created_after_query_is_capped(self):
        query = Ticket(
            key="RHDHBUGS-1",
            summary="Helm install fails with release not found",
            description="Error: release: not found",
            team="RHDH Install",
            components=["Helm Chart"],
            created="2023-01-01T09:00:00.000+0000",
        )
        newer = Ticket(
            key="RHDHBUGS-2",
            summary="Helm install fails with release not found",
            description="Error: release: not found",
            team="RHDH Install",
            components=["Helm Chart"],
            created="2024-01-01T09:00:00.000+0000",
        )
        candidate = score_candidate(query, newer)
        assert candidate.score < DUPLICATE_CLOSE_THRESHOLD
        assert "candidate is newer than this ticket" in candidate.reasons


class TestPolicy:
    def test_missing_assessment_is_unclear_without_requesting_human_repro(self):
        packet = evaluate_packet(by_key()["RHDHBUGS-1007"], [], None, CURRENT_RELEASE)
        assert_unclear_draft(packet)
        assert "reproduce" not in packet.recommended_step.lower()

    def test_still_valid_has_a_current_release_validation_draft(self):
        assessment = load_assessment(str(FIXTURES / "assessments" / "RHDHBUGS-1001.json"))
        packet = evaluate_packet(by_key()["RHDHBUGS-1001"], [], assessment, CURRENT_RELEASE)
        assert packet.verdict == "still_valid"
        assert packet.action == "comment_only"
        assert "Verdict: still_valid" in packet.proposed_comment
        assert "runtime on release 2.1.0" in packet.proposed_comment
        assert packet.recommended_step
        assert "close " not in packet.recommended_step.lower()

    def test_packet_carries_the_priority_suggestion(self):
        assessment = load_assessment(str(FIXTURES / "assessments" / "RHDHBUGS-1001.json"))
        assessment.priority_suggestion = {
            "level": "Major",
            "reason": "Every catalog user loses the filter.",
            "ref": assessment.evidence[0].ref,
        }
        packet = evaluate_packet(by_key()["RHDHBUGS-1001"], [], assessment, CURRENT_RELEASE)
        assert packet.to_dict()["prioritySuggestion"]["level"] == "Major"

    def test_duplicate_hypothesis_without_semantic_proof_is_an_unclear_draft(self):
        assessment = load_assessment(str(FIXTURES / "assessments" / "RHDHBUGS-1002.json"))
        assert assessment.proof == {}
        candidates = rank_candidates(by_key()["RHDHBUGS-1002"], fixture_tickets(), limit=3)
        packet = evaluate_packet(by_key()["RHDHBUGS-1002"], candidates, assessment, CURRENT_RELEASE)
        assert_unclear_draft(packet)
        assert any("proof.sameFailure" in gap for gap in packet.gaps)

    def test_low_lexical_similarity_with_complete_semantic_proof_can_qualify(self):
        tickets = by_key()
        ticket, canonical = tickets["RHDHBUGS-1010"], tickets["RHDHBUGS-1009"]
        ticket.summary = "The next typed letter disappears after narrowing catalog results"
        ticket.description = (
            "Keyboard entry is discarded because applying a facet blurs the search field."
        )
        ticket.links = []
        candidate = score_candidate(ticket, canonical)
        assert candidate.score < DUPLICATE_CLOSE_THRESHOLD
        assessment = load_assessment(str(FIXTURES / "assessments" / "RHDHBUGS-1010.json"))
        packet = evaluate_packet(ticket, [candidate], assessment, CURRENT_RELEASE)
        assert packet.explicit_duplicate_link is False
        assert packet.verdict == "duplicate"
        assert packet.action == "propose_close_duplicate"
        assert packet.confidence >= DUPLICATE_CLOSE_THRESHOLD
        assert packet.target == canonical.key
        assert packet.verification_errors == []

    def test_outward_duplicate_link_with_complete_proof_permits_close_advice(self):
        assessment = load_assessment(str(FIXTURES / "assessments" / "RHDHBUGS-1010.json"))
        candidates = rank_candidates(by_key()["RHDHBUGS-1010"], fixture_tickets(), limit=3)
        packet = evaluate_packet(by_key()["RHDHBUGS-1010"], candidates, assessment, CURRENT_RELEASE)
        assert packet.explicit_duplicate_link is True
        assert packet.action == "propose_close_duplicate"
        assert packet.target == "RHDHBUGS-1009"
        assert packet.verification_errors == []
        assessment.proof = {}
        unproven = evaluate_packet(
            by_key()["RHDHBUGS-1010"], candidates, assessment, CURRENT_RELEASE
        )
        assert unproven.explicit_duplicate_link is True
        assert_unclear_draft(unproven)
        assert any("proof.sameFailure" in gap for gap in unproven.gaps)

    def test_inward_duplicate_link_does_not_clear_close_gate(self):
        # "is duplicated by" means the linked ticket is the duplicate; the
        # queried ticket is canonical and must stay open. An inward link cannot
        # supply the missing semantic proof or authorize reverse closure.
        ticket = by_key()["RHDHBUGS-1002"]
        ticket.links = [Link(type="Duplicate", key="RHDHBUGS-1001", direction="inward")]
        assessment = load_assessment(str(FIXTURES / "assessments" / "RHDHBUGS-1002.json"))
        candidates = rank_candidates(ticket, fixture_tickets(), limit=3)
        packet = evaluate_packet(ticket, candidates, assessment, CURRENT_RELEASE)
        assert packet.explicit_duplicate_link is False
        assert_unclear_draft(packet)

    def test_customer_ticket_still_requires_duplicate_proof(self):
        ticket = by_key()["RHDHBUGS-1003"]
        ticket.links.append(Link(type="Duplicate", key="RHDHBUGS-1001"))
        assessment = Assessment(
            key=ticket.key,
            verdict="duplicate",
            duplicate_of="RHDHBUGS-1001",
            evidence=[
                Evidence(
                    type="jira",
                    ref="RHDHBUGS-1001",
                    why="Same error text.",
                    strength="direct",
                )
            ],
            independent_passes=2,
            agreement=True,
        )
        packet = evaluate_packet(ticket, [], assessment, CURRENT_RELEASE)
        assert packet.customer_signals
        assert packet.action == "comment_only"
        assert packet.proposed_comment
        assert not any("customer-linked" in gap for gap in packet.gaps)

    def test_one_review_pass_blocks_close(self):
        assessment = load_assessment(str(FIXTURES / "assessments" / "RHDHBUGS-1010.json"))
        assessment.independent_passes = 1
        candidates = rank_candidates(by_key()["RHDHBUGS-1010"], fixture_tickets(), limit=3)
        packet = evaluate_packet(by_key()["RHDHBUGS-1010"], candidates, assessment, CURRENT_RELEASE)
        assert_unclear_draft(packet)

    def test_released_fix_with_pr_closes(self):
        assessment = load_assessment(str(FIXTURES / "assessments" / "RHDHBUGS-1006.json"))
        packet = evaluate_packet(by_key()["RHDHBUGS-1006"], [], assessment, CURRENT_RELEASE)
        assert packet.verdict == "already_fixed"
        assert packet.action == "propose_close_fixed"
        assert "2.1.0" in packet.proposed_comment

    def test_fix_release_ahead_of_review_blocks_close(self):
        assessment = load_assessment(str(FIXTURES / "assessments" / "RHDHBUGS-1006.json"))
        packet = evaluate_packet(by_key()["RHDHBUGS-1006"], [], assessment, current_release="2.0.0")
        assert_unclear_draft(packet)
        assert any("newer than the release under review" in gap for gap in packet.gaps)

    def test_unclear_assessment_has_a_bounded_draft(self):
        ticket = by_key()["RHDHBUGS-1007"]
        assessment = Assessment(key=ticket.key, verdict="unclear", evidence=[])
        packet = evaluate_packet(ticket, [], assessment, CURRENT_RELEASE)
        assert_unclear_draft(packet)

    def test_still_valid_without_direct_validation_is_unclear(self):
        ticket = by_key()["RHDHBUGS-1001"]
        assessment = Assessment(
            key=ticket.key,
            verdict="still_valid",
            evidence=[
                Evidence(
                    type="jira",
                    ref="RHDHBUGS-1002",
                    why="A similar report exists.",
                    strength="supporting",
                )
            ],
        )
        packet = evaluate_packet(ticket, [], assessment, CURRENT_RELEASE)
        assert_unclear_draft(packet)

    def test_done_ticket_never_gets_a_close_action(self):
        assessment = load_assessment(str(FIXTURES / "assessments" / "RHDHBUGS-1006.json"))
        packet = evaluate_packet(by_key()["RHDHBUGS-1012"], [], assessment, CURRENT_RELEASE)
        assert packet.action == "abstain"
        assert packet.proposed_comment == ""
        assert any("Done" in gap or "completed" in gap for gap in packet.gaps)

    def test_unreleased_fix_has_an_unclear_draft_without_close_advice(self):
        assessment = load_assessment(str(FIXTURES / "assessments" / "RHDHBUGS-1006.json"))
        assessment.fix_released = False
        packet = evaluate_packet(by_key()["RHDHBUGS-1006"], [], assessment, CURRENT_RELEASE)
        assert_unclear_draft(packet)

    def test_invalid_evidence_is_dropped_and_fails_closed(self):
        document = json.loads(
            (FIXTURES / "assessments" / "RHDHBUGS-1006.json").read_text(encoding="utf-8")
        )
        document["evidence"] = [{"type": "pr", "why": "missing ref"}]
        from bugtriage.policy import parse_assessment

        assessment = parse_assessment(document)
        assert assessment.invalid_evidence
        packet = evaluate_packet(by_key()["RHDHBUGS-1006"], [], assessment, CURRENT_RELEASE)
        assert_unclear_draft(packet)
        assert any("invalid evidence" in gap for gap in packet.gaps)

    def test_verifier_rejects_close_without_direct_evidence(self):
        packet = Packet(
            key="RHDHBUGS-1",
            summary="x",
            status="Backlog",
            verdict="already_fixed",
            confidence=0.95,
            confidence_basis=[],
            action="propose_close_fixed",
            recommended_step="close",
            evidence=[
                Evidence(type="jira", ref="RHDHBUGS-2", why="support", strength="supporting")
            ],
            duplicate_candidates=[],
            current_release=CURRENT_RELEASE,
            independent_passes=2,
            agreement=True,
        )
        errors = verify_packet(packet, by_key()["RHDHBUGS-1006"])
        assert any("direct evidence" in error for error in errors)


class TestReport:
    def _packet(self):
        assessment = load_assessment(str(FIXTURES / "assessments" / "RHDHBUGS-1010.json"))
        candidates = rank_candidates(by_key()["RHDHBUGS-1010"], fixture_tickets(), limit=3)
        return evaluate_packet(by_key()["RHDHBUGS-1010"], candidates, assessment, CURRENT_RELEASE)

    def test_comment_marks_dry_run_and_never_posts(self):
        comment = self._packet().proposed_comment
        assert "Recommended next step:" in comment
        assert "Proof:" in comment
        assert "https://redhat.atlassian.net/browse/RHDHBUGS-1009" in comment
        assert self._packet().action == "propose_close_duplicate"
        assert "```" not in comment
        assert "closing as" not in comment.lower()

    def test_fixed_comment_links_the_pr_and_release(self):
        assessment = load_assessment(str(FIXTURES / "assessments" / "RHDHBUGS-1006.json"))
        packet = evaluate_packet(by_key()["RHDHBUGS-1006"], [], assessment, CURRENT_RELEASE)
        comment = packet.proposed_comment
        assert "[PR #999](https://github.com/redhat-developer/rhdh/pull/999)" in comment
        assert "https://github.com/redhat-developer/rhdh/releases/tag/v2.1.0" in comment

    def test_batch_report_has_method_and_controls(self):
        packet = self._packet()
        rendered = render_report(
            [packet],
            by_key(),
            generated_at="2026-11-09T10:00:00+00:00",
            as_of=AS_OF,
            current_release="2.1.0",
            jql="project = RHDHBUGS",
            sample_size=1,
            control_count=1,
            backlog_size=12,
            excluded=[],
            selection={
                "RHDHBUGS-1010": {
                    "kind": "control",
                    "controlLabel": "duplicate",
                    "stratum": "RHDH Frontend Plugins & UI",
                }
            },
            thresholds={"duplicate": 0.85, "fixed": 0.80, "obsolete": 0.80},
        )
        assert "Draft stage" in rendered
        assert "control bugs" in rendered
        assert "0.85" in rendered
        assert "nothing has been posted" in rendered.lower()

    def test_manifest_declares_no_writes(self):
        packet = self._packet()
        manifest = render_manifest(
            generated_at="2026-11-09T10:00:00+00:00",
            as_of=AS_OF,
            current_release="2.1.0",
            jql="project = RHDHBUGS",
            input_path="issues.json",
            sample_path="sample.json",
            assessments_path="assessments",
            output_path="out",
            backlog_size=12,
            sample_size=1,
            control_count=1,
            packets=[packet],
            thresholds={"duplicate": 0.85},
            policy_version=1,
        )
        assert manifest["dryRun"] is True
        assert manifest["writes"] == []
        assert manifest["counts"]["closeProposals"] == 1


class TestRun:
    def test_end_to_end_outputs(self, tmp_path):
        sample = sample_manifest(tmp_path)
        out = tmp_path / "run"
        result = run(
            RunConfig(
                input_path=str(FIXTURES / "issues.json"),
                output_dir=str(out),
                sample_path=str(sample),
                assessments_dir=assessment_directory(tmp_path),
                current_release="2.1.0",
                release_evidence=RELEASE_EVIDENCE,
                as_of="2026-11-09",
            )
        )
        assert len(result.packets) == 7
        assert sum(result.manifest["commentPolicy"]["counts"].values()) == 7
        assert result.manifest["commentPolicy"]["cooldownDays"] == 14
        assert result.manifest["commentPolicy"]["commentVisibility"] == {
            "type": "group",
            "value": "Red Hat Employee",
        }
        # Two phases: the triage decision and the fix handoff.
        assert sorted(path.name for path in out.iterdir()) == [
            "01-triage",
            "02-fixes",
            "START-HERE.md",
            "run.json",
        ]
        assert json.loads((out / "run.json").read_text())["selected"] == len(result.packets)
        triage = out / "01-triage"
        assert (triage / "START-HERE.md").is_file()
        assert (triage / "comments").is_dir()
        assert len(list((triage / "comments").glob("*.md"))) == 7
        assert (triage / "audit" / "bugs").is_dir()
        assert (triage / "audit" / "METHOD.md").is_file()
        assert (triage / "audit" / "RUN.md").is_file()
        start = (triage / "START-HERE.md").read_text(encoding="utf-8")
        assert "## Decisions" in start
        assert "Fix cases: pull request" in start
        intake = (out / "START-HERE.md").read_text(encoding="utf-8")
        assert "RHDHBUGS-1006" in intake
        packets = json.loads((triage / "audit" / "packets.json").read_text(encoding="utf-8"))
        assert packets["dryRun"] is True
        assert packets["meta"]["writes"] == []
        assert packets["meta"]["counts"]["packets"] == 7
        comments = "\n".join(
            path.read_text(encoding="utf-8") for path in (triage / "comments").glob("*.md")
        )
        assert "[PR #999]" in comments
        close = [item for item in packets["packets"] if item["action"].startswith("propose_close")]
        assert {item["key"] for item in close} == {"RHDHBUGS-1006", "RHDHBUGS-1010"}
        assert all(item["evidence"] for item in close)
        assert not any(
            item["action"].startswith("propose_close") and item["customerSignals"]
            for item in packets["packets"]
        )

    def test_missing_sample_key_fails_closed(self, tmp_path):
        sample = tmp_path / "sample.json"
        sample.write_text(
            json.dumps(
                {
                    "schemaVersion": 3,
                    "currentRelease": CURRENT_RELEASE,
                    "scope": "all-open",
                    "tickets": [{"key": "RHDHBUGS-9999", "kind": "aged"}],
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(RunError, match="missing from the export"):
            run(
                RunConfig(
                    input_path=str(FIXTURES / "issues.json"),
                    output_dir=str(tmp_path / "run"),
                    sample_path=str(sample),
                    current_release=CURRENT_RELEASE,
                    release_evidence=RELEASE_EVIDENCE,
                    assessments_dir=assessment_directory(tmp_path),
                )
            )

    def test_malformed_assessment_aborts(self, tmp_path):
        sample = sample_manifest(tmp_path)
        assessments = tmp_path / "assessments"
        assessments.mkdir()
        (assessments / "RHDHBUGS-1001.json").write_text("{not json", encoding="utf-8")
        with pytest.raises(RunError, match="invalid assessment"):
            run(
                RunConfig(
                    input_path=str(FIXTURES / "issues.json"),
                    output_dir=str(tmp_path / "run"),
                    sample_path=str(sample),
                    assessments_dir=str(assessments),
                    current_release=CURRENT_RELEASE,
                    release_evidence=RELEASE_EVIDENCE,
                    as_of="2026-11-09",
                )
            )


class TestEvaluate:
    def test_evaluation_reports_no_false_close(self, tmp_path):
        labels = load_truth(str(FIXTURES / "truth.json"))
        config = SelectionConfig(
            current_release=CURRENT_RELEASE, size=0, controls=[Control(k) for k in labels]
        )
        sample = tmp_path / "labelled.json"
        sample.write_text(
            json.dumps(
                build_sample_manifest(fixture_tickets(), config, AS_OF, "project = RHDHBUGS")
            )
        )
        out = tmp_path / "run"
        run(
            RunConfig(
                input_path=str(FIXTURES / "issues.json"),
                output_dir=str(out),
                sample_path=str(sample),
                assessments_dir=assessment_directory(tmp_path),
                current_release=CURRENT_RELEASE,
                release_evidence=RELEASE_EVIDENCE,
                as_of="2026-11-09",
            )
        )
        packets = json.loads(
            (out / "01-triage" / "audit" / "packets.json").read_text(encoding="utf-8")
        )
        observed = [
            Packet(
                key=item["key"],
                summary=item["summary"],
                status=item["status"],
                verdict=item["verdict"],
                confidence=item["confidence"],
                confidence_basis=item["confidenceBasis"],
                action=item["action"],
                recommended_step=item["recommendedStep"],
                evidence=[],
                duplicate_candidates=[],
                current_release=CURRENT_RELEASE,
                target=item.get("target", ""),
            )
            for item in packets["packets"]
        ]
        result = evaluate(observed, load_truth(str(FIXTURES / "truth.json")))
        assert result.false_closes == []
        assert result.false_conclusions == []
        assert result.strict_passed
        assert result.precision["duplicate"] == 1.0
        assert result.precision["already_fixed"] == 1.0
        assert result.coverage == 1.0
        assert result.abstained == 5
        assert result.decision_ready == 2

    def test_unexercised_close_dispositions_are_not_rendered_as_zero_percent(self):
        packet = Packet(
            key="RHDHBUGS-1001",
            summary="still valid",
            status="Backlog",
            verdict="still_valid",
            confidence=0.8,
            confidence_basis=[],
            action="comment_only",
            recommended_step="keep open",
            evidence=[],
            duplicate_candidates=[],
            current_release=CURRENT_RELEASE,
            target="",
        )
        result = evaluate([packet], {"RHDHBUGS-1001": {"verdict": "still_valid"}})
        rendered = render_evaluation(result)
        assert "`duplicate`" not in rendered
        assert "`already_fixed`" not in rendered

    def test_false_close_is_detected(self):
        packet = Packet(
            key="RHDHBUGS-1001",
            summary="still valid",
            status="Backlog",
            verdict="duplicate",
            confidence=0.9,
            confidence_basis=[],
            action="propose_close_duplicate",
            recommended_step="close",
            evidence=[],
            duplicate_candidates=[],
            current_release=CURRENT_RELEASE,
            target="RHDHBUGS-1002",
        )
        result = evaluate([packet], {"RHDHBUGS-1001": {"verdict": "still_valid"}})
        assert len(result.false_closes) == 1


class TestAdapters:
    def test_acli_json_shapes(self):
        assert parse_acli_json('[{"key": "A-1"}]') == [{"key": "A-1"}]
        assert parse_acli_json('{"issues": [{"key": "A-1"}]}') == [{"key": "A-1"}]
        with pytest.raises(JiraAdapterError):
            parse_acli_json("not json")
        with pytest.raises(JiraAdapterError):
            parse_acli_json('{"value": 1}')

    def test_acli_search_is_read_only_and_paginates(self, monkeypatch):
        captured = {}

        def fake_run(args, **kwargs):
            captured["args"] = args

            class Result:
                returncode = 0
                stdout = '[{"key": "RHDHBUGS-1"}]'
                stderr = ""

            return Result()

        monkeypatch.setattr(subprocess, "run", fake_run)
        issues = search_acli("project = RHDHBUGS")
        assert issues == [{"key": "RHDHBUGS-1"}]
        assert captured["args"][:4] == ["acli", "jira", "workitem", "search"]
        assert "--paginate" in captured["args"]
        assert "edit" not in captured["args"]
        assert "create" not in captured["args"]

    def test_forge_cache_and_normalization(self, tmp_path):
        cache_path = tmp_path / "gh.json"
        cache_path.write_text(
            json.dumps(
                {
                    "pulls": {
                        "https://github.com/x/y/pull/1": {
                            "state": "MERGED",
                            "mergedAt": "2026-01-01T00:00:00Z",
                            "mergeCommit": {"oid": "abc1234"},
                            "baseRefName": "main",
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        cache = load_cache(str(cache_path))
        pull = lookup_pr("https://github.com/x/y/pull/1", cache, use_gh=False)
        assert pull["merged"] is True
        assert pull["mergeCommit"] == "abc1234"
        assert normalize_pr({"state": "OPEN"}, "u")["merged"] is False

    def test_collect_searches_linked_jira_keys_for_prs(self):
        # A fix can land under the canonical bug's key while this ticket stays
        # open, so the collector must search linked keys, not only its own.
        ticket = by_key()["RHDHBUGS-1010"]
        cache = {
            "https://github.com/redhat-developer/rhdh/pull/888": {
                "url": "https://github.com/redhat-developer/rhdh/pull/888",
                "title": "RHDHBUGS-1009 restore search input focus",
                "state": "MERGED",
                "mergedAt": "2024-01-01T00:00:00Z",
            }
        }
        evidence = collect_for_ticket(ticket, cache, use_gh=False)
        found = [pull for pull in evidence["pullRequests"] if pull["url"].endswith("/pull/888")]
        assert found
        assert found[0]["foundVia"] == "RHDHBUGS-1009"

    def test_collect_writes_one_evidence_file_per_ticket(self, tmp_path):
        sample = sample_manifest(tmp_path)
        out = tmp_path / "evidence"
        written = collect(
            CollectConfig(
                input_path=str(FIXTURES / "issues.json"),
                sample_path=str(sample),
                output_dir=str(out),
                use_gh=False,
            )
        )
        assert len(written) == 7
        assert (out / "index.json").is_file()
        evidence = json.loads((out / "RHDHBUGS-1006.json").read_text(encoding="utf-8"))
        assert evidence["pullRequests"][0]["url"].endswith("/pull/999")
        assert evidence["kind"] == "all-open"


class TestDryRunInvariant:
    def test_cli_has_no_apply_or_post_command(self):
        parser = cli.build_parser()
        help_text = parser.format_help()
        assert "apply" not in help_text.lower()
        assert "post" not in help_text.lower()

    def test_run_manifest_records_zero_writes_without_external_commands(
        self, tmp_path, monkeypatch
    ):
        def reject_external_command(*args, **kwargs):
            pytest.fail(f"offline triage executed an external command: {args!r}")

        monkeypatch.setattr(subprocess, "run", reject_external_command)
        sample = sample_manifest(tmp_path)
        out = tmp_path / "run"
        result = run(
            RunConfig(
                input_path=str(FIXTURES / "issues.json"),
                output_dir=str(out),
                sample_path=str(sample),
                assessments_dir=assessment_directory(tmp_path),
                current_release=CURRENT_RELEASE,
                release_evidence=RELEASE_EVIDENCE,
                as_of="2026-11-09",
            )
        )
        assert result.manifest["writes"] == []
        assert result.manifest["dryRun"] is True


class TestCatalogMembership:
    def test_catalog_entry_and_harness_metadata(self):
        catalog = json.loads(
            (
                PROJECT_ROOT / "skills" / "meta" / "setup-rhdh-skills" / "assets" / "catalog.json"
            ).read_text(encoding="utf-8")
        )
        entry = next(item for item in catalog["skills"] if item["name"] == "rhdh-bug-triage")
        assert entry["category"] == "jira"
        assert entry["invocation"] == "model"
        assert "rhdh-jira-api" in entry["requiresSkills"]
        assert (SKILL_ROOT / "agents" / "openai.yaml").is_file()
