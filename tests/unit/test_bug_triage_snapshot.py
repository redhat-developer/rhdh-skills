"""Offline regression tests for the file-backed Jira snapshot path.

All fixtures use exclusively synthetic, non-security issues. No actual Jira
data or internal details appear anywhere. The snapshot path must never
invoke live Jira.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest import mock

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = PROJECT_ROOT / "skills" / "jira" / "rhdh-bug-triage" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from bugtriage.cli import build_parser  # noqa: E402
from bugtriage.model import CANDIDATE_LABEL, TRIAGED_LABEL  # noqa: E402
from bugtriage.selection import SelectionConfig, select_sample  # noqa: E402
from bugtriage.snapshot import (  # noqa: E402
    SNAPSHOT_REQUIRED_FIELDS,
    SnapshotError,
    load_snapshot_backlog,
    load_snapshot_export,
    load_snapshot_tickets,
    snapshot_query_spec,
)


def _snapshot_metadata(**overrides):
    meta = {
        "source": "synthetic test export",
        "exportedAt": "2026-12-01T00:00:00Z",
        "scope": "unit test fixture",
        "freshness": "static fixture",
        "coverage": "complete for test purposes",
    }
    meta.update(overrides)
    return meta


def _synthetic_issue(key, summary="Sidebar renders incorrectly on resize", **field_overrides):
    fields = {
        "summary": summary,
        "description": "The sidebar panel does not reflow when the window is resized below 768px.",
        "status": {"name": "Backlog", "category": {"name": "To Do"}},
        "resolution": None,
        "created": "2026-06-01T10:00:00.000+0000",
        "updated": "2026-07-01T10:00:00.000+0000",
        "priority": {"name": "Major"},
        "issuetype": {"name": "Bug"},
        "components": [{"name": "UI"}],
        "labels": [CANDIDATE_LABEL],
        "fixVersions": [],
        "versions": [],
        "assignee": None,
        "reporter": {"displayName": "Test Reporter"},
        "comment": {"total": 0, "comments": []},
        "issuelinks": [],
    }
    fields.update(field_overrides)
    return {"key": key, "fields": fields}


def _snapshot_document(*issues, **overrides):
    doc = {
        "snapshot": _snapshot_metadata(),
        "issues": list(issues),
    }
    doc.update(overrides)
    return doc


def _write_snapshot(tmp_path, document, name="snapshot.json"):
    path = tmp_path / name
    path.write_text(json.dumps(document), encoding="utf-8")
    return str(path)


# ---------------------------------------------------------------------------
# load_snapshot_export
# ---------------------------------------------------------------------------


class TestLoadSnapshotExport:
    def test_loads_valid_snapshot(self, tmp_path):
        issue = _synthetic_issue("RHDHBUGS-5001")
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        result = load_snapshot_export(path)
        assert result["provenance"]["adapter"] == "snapshot"
        assert len(result["issues"]) == 1
        assert result["issues"][0]["key"] == "RHDHBUGS-5001"
        assert result["provenance"]["snapshotSource"] == "synthetic test export"

    def test_field_names_merged(self, tmp_path):
        issue = _synthetic_issue("RHDHBUGS-5002")
        doc = _snapshot_document(
            issue,
            fieldNames={"customfield_10001": "Team"},
        )
        path = _write_snapshot(tmp_path, doc)
        result = load_snapshot_export(path)
        assert result["fieldNames"]["customfield_10001"] == "Team"

    def test_supplementary_field_names(self, tmp_path):
        issue = _synthetic_issue("RHDHBUGS-5003")
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        result = load_snapshot_export(path, field_names={"customfield_99": "Extra Field"})
        assert result["fieldNames"]["customfield_99"] == "Extra Field"

    def test_provenance_records_snapshot_metadata(self, tmp_path):
        issue = _synthetic_issue("RHDHBUGS-5004")
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        result = load_snapshot_export(path)
        prov = result["provenance"]
        assert prov["snapshotExportedAt"] == "2026-12-01T00:00:00Z"
        assert prov["snapshotScope"] == "unit test fixture"
        assert prov["snapshotFreshness"] == "static fixture"
        assert prov["snapshotCoverage"] == "complete for test purposes"

    def test_multiple_issues(self, tmp_path):
        issues = [
            _synthetic_issue("RHDHBUGS-5010", "Button alignment off"),
            _synthetic_issue("RHDHBUGS-5011", "Table sort order wrong"),
        ]
        path = _write_snapshot(tmp_path, _snapshot_document(*issues))
        result = load_snapshot_export(path)
        assert len(result["issues"]) == 2


# ---------------------------------------------------------------------------
# Error cases: missing / malformed files
# ---------------------------------------------------------------------------


class TestSnapshotErrors:
    def test_missing_file(self, tmp_path):
        with pytest.raises(SnapshotError, match="does not exist"):
            load_snapshot_export(str(tmp_path / "nonexistent.json"))

    def test_not_json(self, tmp_path):
        path = tmp_path / "bad.json"
        path.write_text("not json at all", encoding="utf-8")
        with pytest.raises(SnapshotError, match="not valid JSON"):
            load_snapshot_export(str(path))

    def test_not_object(self, tmp_path):
        path = tmp_path / "list.json"
        path.write_text("[1, 2, 3]", encoding="utf-8")
        with pytest.raises(SnapshotError, match="JSON object"):
            load_snapshot_export(str(path))

    def test_missing_snapshot_metadata(self, tmp_path):
        doc = {"issues": [_synthetic_issue("RHDHBUGS-5020")]}
        path = _write_snapshot(tmp_path, doc)
        with pytest.raises(SnapshotError, match='"snapshot" object'):
            load_snapshot_export(path)

    def test_missing_metadata_field(self, tmp_path):
        doc = _snapshot_document(_synthetic_issue("RHDHBUGS-5021"))
        del doc["snapshot"]["scope"]
        path = _write_snapshot(tmp_path, doc)
        with pytest.raises(SnapshotError, match='"scope"'):
            load_snapshot_export(path)

    def test_empty_metadata_field(self, tmp_path):
        doc = _snapshot_document(_synthetic_issue("RHDHBUGS-5022"))
        doc["snapshot"]["source"] = ""
        path = _write_snapshot(tmp_path, doc)
        with pytest.raises(SnapshotError, match='"source"'):
            load_snapshot_export(path)

    def test_invalid_exported_at(self, tmp_path):
        doc = _snapshot_document(_synthetic_issue("RHDHBUGS-5023"))
        doc["snapshot"]["exportedAt"] = "not-a-date"
        path = _write_snapshot(tmp_path, doc)
        with pytest.raises(SnapshotError, match="ISO-8601"):
            load_snapshot_export(path)

    def test_no_issues(self, tmp_path):
        doc = _snapshot_document()
        path = _write_snapshot(tmp_path, doc)
        with pytest.raises(SnapshotError, match="no issues"):
            load_snapshot_export(path)

    def test_malformed_issue_key(self, tmp_path):
        doc = _snapshot_document({"key": "bad", "fields": {"summary": "x"}})
        path = _write_snapshot(tmp_path, doc)
        with pytest.raises(SnapshotError, match="invalid"):
            load_snapshot_export(path)


# ---------------------------------------------------------------------------
# load_snapshot_backlog
# ---------------------------------------------------------------------------


class TestLoadSnapshotBacklog:
    def test_loads_valid_backlog(self, tmp_path):
        issues = [
            _synthetic_issue("RHDHBUGS-5030", "Chart tooltip missing"),
            _synthetic_issue("RHDHBUGS-5031", "Chart axis label overlap"),
        ]
        path = _write_snapshot(tmp_path, _snapshot_document(*issues))
        result = load_snapshot_backlog(path)
        assert result["provenance"]["adapter"] == "snapshot"
        assert len(result["issues"]) == 2
        assert len(result["provenance"]["parts"]) == 1
        assert result["provenance"]["parts"][0]["level"] == "snapshot"
        assert result["provenance"]["parts"][0]["count"] == 2

    def test_host_provenance_parts_preserved(self, tmp_path):
        issue = _synthetic_issue("RHDHBUGS-5032")
        doc = _snapshot_document(issue)
        doc["provenance"] = {
            "parts": [
                {"level": "search-level", "count": 1, "jql": "test query"},
            ]
        }
        path = _write_snapshot(tmp_path, doc)
        result = load_snapshot_backlog(path)
        assert result["provenance"]["parts"][0]["jql"] == "test query"


# ---------------------------------------------------------------------------
# load_snapshot_tickets
# ---------------------------------------------------------------------------


class TestLoadSnapshotTickets:
    def test_returns_ticket_objects(self, tmp_path):
        issue = _synthetic_issue("RHDHBUGS-5040", "Panel flicker on tab switch")
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        tickets = load_snapshot_tickets(path)
        assert len(tickets) == 1
        assert tickets[0].key == "RHDHBUGS-5040"
        assert tickets[0].summary == "Panel flicker on tab switch"
        assert tickets[0].priority == "Major"

    def test_eligible_ticket_has_candidate_label(self, tmp_path):
        issue = _synthetic_issue("RHDHBUGS-5041")
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        tickets = load_snapshot_tickets(path)
        assert CANDIDATE_LABEL in tickets[0].labels

    def test_unlabelled_ticket_excluded_by_selection(self, tmp_path):
        """An issue without the opt-in label normalizes but is not eligible."""
        issue = _synthetic_issue("RHDHBUGS-5042", labels=[])
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        tickets = load_snapshot_tickets(path)
        assert CANDIDATE_LABEL not in tickets[0].labels


# ---------------------------------------------------------------------------
# CLI integration: no live Jira invocation
# ---------------------------------------------------------------------------


class TestCLISnapshotFetch:
    def test_fetch_from_snapshot(self, tmp_path):
        issue = _synthetic_issue("RHDHBUGS-5050", "Dialog does not close on Escape")
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        out = str(tmp_path / "export.json")
        parser = build_parser()
        args = parser.parse_args(["fetch", "--snapshot", path, "--out", out])
        rc = args.func(args)
        assert rc == 0
        document = json.loads(Path(out).read_text())
        assert len(document["issues"]) == 1
        assert document["provenance"]["adapter"] == "snapshot"

    @mock.patch("bugtriage.jira._run_acli")
    def test_fetch_snapshot_never_calls_acli(self, mock_acli, tmp_path):
        issue = _synthetic_issue("RHDHBUGS-5051")
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        out = str(tmp_path / "export.json")
        parser = build_parser()
        args = parser.parse_args(["fetch", "--snapshot", path, "--out", out])
        args.func(args)
        mock_acli.assert_not_called()


class TestCLISnapshotBacklog:
    def test_backlog_from_snapshot(self, tmp_path):
        issue = _synthetic_issue("RHDHBUGS-5060", "Breadcrumb trail wraps on long paths")
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        out = str(tmp_path / "backlog.json")
        parser = build_parser()
        args = parser.parse_args(["backlog", "--snapshot", path, "--out", out])
        rc = args.func(args)
        assert rc == 0
        document = json.loads(Path(out).read_text())
        assert len(document["issues"]) == 1
        assert document["provenance"]["adapter"] == "snapshot"

    @mock.patch("bugtriage.jira._run_acli")
    def test_backlog_snapshot_never_calls_acli(self, mock_acli, tmp_path):
        issue = _synthetic_issue("RHDHBUGS-5061")
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        out = str(tmp_path / "backlog.json")
        parser = build_parser()
        args = parser.parse_args(["backlog", "--snapshot", path, "--out", out])
        args.func(args)
        mock_acli.assert_not_called()


# ---------------------------------------------------------------------------
# Comparison coverage: snapshot export feeds selection unchanged
# ---------------------------------------------------------------------------


class TestSnapshotSelectionIntegration:
    def test_snapshot_export_feeds_select(self, tmp_path):
        """A snapshot export is consumed by the select command unchanged."""
        from datetime import datetime, timezone

        from bugtriage.run import build_sample_manifest
        from bugtriage.selection import SelectionConfig

        issues = [
            _synthetic_issue(
                "RHDHBUGS-5070",
                "Search results page shows stale cache",
                labels=[CANDIDATE_LABEL],
                priority={"name": "Major"},
            ),
            _synthetic_issue(
                "RHDHBUGS-5071",
                "Settings page layout broken after theme switch",
                labels=[CANDIDATE_LABEL],
                priority={"name": "Normal"},
            ),
        ]
        path = _write_snapshot(tmp_path, _snapshot_document(*issues))
        tickets = load_snapshot_tickets(path)

        config = SelectionConfig(
            size=5,
            current_release="2.1.0",
        )
        as_of = datetime(2026, 12, 9, tzinfo=timezone.utc)
        manifest = build_sample_manifest(tickets, config, as_of, "snapshot")
        assert manifest["eligibleCount"] == 2
        assert len(manifest["tickets"]) == 2
        keys = [t["key"] for t in manifest["tickets"]]
        assert "RHDHBUGS-5070" in keys
        assert "RHDHBUGS-5071" in keys

    def test_unlabelled_excluded_from_selection(self, tmp_path):
        """Tickets without the opt-in label are excluded by selection."""
        from datetime import datetime, timezone

        from bugtriage.run import build_sample_manifest
        from bugtriage.selection import SelectionConfig

        issues = [
            _synthetic_issue(
                "RHDHBUGS-5072",
                "Eligible with label",
                labels=[CANDIDATE_LABEL],
            ),
            _synthetic_issue(
                "RHDHBUGS-5073",
                "No opt-in label",
                labels=[],
            ),
        ]
        path = _write_snapshot(tmp_path, _snapshot_document(*issues))
        tickets = load_snapshot_tickets(path)

        config = SelectionConfig(size=5, current_release="2.1.0")
        as_of = datetime(2026, 12, 9, tzinfo=timezone.utc)
        manifest = build_sample_manifest(tickets, config, as_of, "snapshot")
        assert manifest["eligibleCount"] == 1
        selected_keys = [t["key"] for t in manifest["tickets"]]
        assert "RHDHBUGS-5072" in selected_keys
        assert "RHDHBUGS-5073" not in selected_keys


# ---------------------------------------------------------------------------
# snapshot_query_spec: single-sourced query retrieval
# ---------------------------------------------------------------------------


class TestSnapshotQuerySpec:
    def test_returns_default_jql(self):
        from bugtriage.run import default_jql

        spec = snapshot_query_spec()
        assert spec["jql"] == default_jql()

    def test_contains_required_fields(self):
        spec = snapshot_query_spec()
        assert "requiredFields" in spec
        assert "summary" in spec["requiredFields"]
        assert "status" in spec["requiredFields"]
        assert "labels" in spec["requiredFields"]
        assert "comment" in spec["requiredFields"]
        assert "issuelinks" in spec["requiredFields"]

    def test_contains_backlog_queries(self):
        spec = snapshot_query_spec()
        assert "backlogOpenJql" in spec
        assert "backlogClosedJql" in spec
        assert "RHDHBUGS" in spec["backlogOpenJql"]
        assert "fixVersion" in spec["backlogClosedJql"]

    def test_contains_backlog_search_fields(self):
        spec = snapshot_query_spec()
        assert "backlogSearchFields" in spec
        assert "key" in spec["backlogSearchFields"]
        assert "summary" in spec["backlogSearchFields"]

    def test_contains_guidance_note(self):
        spec = snapshot_query_spec()
        assert "note" in spec
        assert "bounded" in spec["note"].lower()

    def test_required_fields_match_constant(self):
        spec = snapshot_query_spec()
        assert spec["requiredFields"] == list(SNAPSHOT_REQUIRED_FIELDS)


# ---------------------------------------------------------------------------
# CLI query command
# ---------------------------------------------------------------------------


class TestCLIQueryCommand:
    def test_query_json_output(self, capsys):
        parser = build_parser()
        args = parser.parse_args(["query", "--json"])
        rc = args.func(args)
        assert rc == 0
        output = json.loads(capsys.readouterr().out)
        assert "jql" in output
        assert "requiredFields" in output
        assert "backlogOpenJql" in output

    def test_query_text_output(self, capsys):
        parser = build_parser()
        args = parser.parse_args(["query"])
        rc = args.func(args)
        assert rc == 0
        text = capsys.readouterr().out
        assert "Default candidate query" in text
        assert "Required fields" in text

    @mock.patch("bugtriage.jira._run_acli")
    def test_query_never_calls_acli(self, mock_acli):
        parser = build_parser()
        args = parser.parse_args(["query", "--json"])
        args.func(args)
        mock_acli.assert_not_called()


# ---------------------------------------------------------------------------
# Key routing: query --key
# ---------------------------------------------------------------------------


class TestQueryKeyRouting:
    def test_query_key_returns_single_key_mode(self, capsys):
        parser = build_parser()
        args = parser.parse_args(["query", "--key", "RHDHBUGS-9001", "--json"])
        rc = args.func(args)
        assert rc == 0
        output = json.loads(capsys.readouterr().out)
        assert output["mode"] == "single_key"
        assert output["key"] == "RHDHBUGS-9001"
        assert "RHDHBUGS-9001" in output["jql"]

    def test_query_no_key_returns_batch_mode(self, capsys):
        parser = build_parser()
        args = parser.parse_args(["query", "--json"])
        rc = args.func(args)
        assert rc == 0
        output = json.loads(capsys.readouterr().out)
        assert output["mode"] == "batch"
        assert "key" not in output

    def test_query_key_has_required_fields(self, capsys):
        parser = build_parser()
        args = parser.parse_args(["query", "--key", "RHDHBUGS-9002", "--json"])
        args.func(args)
        output = json.loads(capsys.readouterr().out)
        assert "requiredFields" in output
        assert "summary" in output["requiredFields"]

    def test_query_key_text_output(self, capsys):
        parser = build_parser()
        args = parser.parse_args(["query", "--key", "RHDHBUGS-9003"])
        rc = args.func(args)
        assert rc == 0
        text = capsys.readouterr().out
        assert "Single-issue query" in text
        assert "RHDHBUGS-9003" in text

    def test_query_key_invalid_key_fails(self):
        from bugtriage.snapshot import snapshot_query_spec

        with pytest.raises(ValueError, match="invalid issue key"):
            snapshot_query_spec(key="bad-key")


# ---------------------------------------------------------------------------
# Key routing: select --key
# ---------------------------------------------------------------------------


class TestSelectKeyRouting:
    def test_select_named_key_picks_only_that_key(self, tmp_path):
        """Named key selects only the target, even with other eligible issues."""
        from datetime import datetime, timezone

        from bugtriage.run import build_sample_manifest
        from bugtriage.selection import SelectionConfig

        issues = [
            _synthetic_issue(
                "RHDHBUGS-9010",
                "Target issue without candidate label",
                labels=[],
                priority={"name": "Major"},
            ),
            _synthetic_issue(
                "RHDHBUGS-9011",
                "Distractor with candidate label",
                labels=[CANDIDATE_LABEL],
                priority={"name": "Normal"},
            ),
        ]
        path = _write_snapshot(tmp_path, _snapshot_document(*issues))
        tickets = load_snapshot_tickets(path)

        config = SelectionConfig(
            size=5,
            current_release="2.1.0",
            target_key="RHDHBUGS-9010",
        )
        as_of = datetime(2026, 12, 9, tzinfo=timezone.utc)
        manifest = build_sample_manifest(tickets, config, as_of, "snapshot")
        assert len(manifest["tickets"]) == 1
        assert manifest["tickets"][0]["key"] == "RHDHBUGS-9010"
        assert manifest["tickets"][0]["kind"] == "named"

    def test_select_named_key_bypasses_label_gate(self, tmp_path):
        """A named key without the candidate label is still selected."""
        from datetime import datetime, timezone

        from bugtriage.run import build_sample_manifest
        from bugtriage.selection import SelectionConfig

        issue = _synthetic_issue("RHDHBUGS-9020", "Unlabelled target", labels=[])
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        tickets = load_snapshot_tickets(path)

        config = SelectionConfig(
            size=5,
            current_release="2.1.0",
            target_key="RHDHBUGS-9020",
        )
        as_of = datetime(2026, 12, 9, tzinfo=timezone.utc)
        manifest = build_sample_manifest(tickets, config, as_of, "snapshot")
        assert len(manifest["tickets"]) == 1
        assert manifest["tickets"][0]["key"] == "RHDHBUGS-9020"

    def test_select_named_key_rejects_done_issue(self, tmp_path):
        """A Done issue is ineligible even when named."""
        from datetime import datetime, timezone

        from bugtriage.selection import SelectionConfig, select_sample

        issue = _synthetic_issue(
            "RHDHBUGS-9030",
            "Done issue",
            status={"name": "Closed", "category": {"name": "Done"}},
            resolution={"name": "Done"},
        )
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        tickets = load_snapshot_tickets(path)

        config = SelectionConfig(
            size=5,
            current_release="2.1.0",
            target_key="RHDHBUGS-9030",
        )
        as_of = datetime(2026, 12, 9, tzinfo=timezone.utc)
        with pytest.raises(ValueError, match="not eligible.*done"):
            select_sample(tickets, config, as_of)

    def test_select_named_key_rejects_triaged_issue(self, tmp_path):
        """An already-triaged issue is ineligible even when named."""
        from datetime import datetime, timezone

        from bugtriage.model import TRIAGED_LABEL
        from bugtriage.selection import SelectionConfig, select_sample

        issue = _synthetic_issue(
            "RHDHBUGS-9031",
            "Already triaged",
            labels=[TRIAGED_LABEL],
        )
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        tickets = load_snapshot_tickets(path)

        config = SelectionConfig(
            size=5,
            current_release="2.1.0",
            target_key="RHDHBUGS-9031",
        )
        as_of = datetime(2026, 12, 9, tzinfo=timezone.utc)
        with pytest.raises(ValueError, match="not eligible.*triaged"):
            select_sample(tickets, config, as_of)

    def test_select_named_key_missing_from_input(self, tmp_path):
        """A key not in the input fails with a specific error."""
        from datetime import datetime, timezone

        from bugtriage.selection import SelectionConfig, select_sample

        issue = _synthetic_issue("RHDHBUGS-9040", "Present issue")
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        tickets = load_snapshot_tickets(path)

        config = SelectionConfig(
            size=5,
            current_release="2.1.0",
            target_key="RHDHBUGS-9999",
        )
        as_of = datetime(2026, 12, 9, tzinfo=timezone.utc)
        with pytest.raises(ValueError, match="not present in the input"):
            select_sample(tickets, config, as_of)

    def test_select_named_key_no_batch_fallback(self, tmp_path):
        """Named key routing never falls back to batch selection."""
        from datetime import datetime, timezone

        from bugtriage.run import build_sample_manifest
        from bugtriage.selection import SelectionConfig

        issues = [
            _synthetic_issue("RHDHBUGS-9050", "Target", labels=[]),
            _synthetic_issue(
                "RHDHBUGS-9051",
                "Batch candidate",
                labels=[CANDIDATE_LABEL],
            ),
        ]
        path = _write_snapshot(tmp_path, _snapshot_document(*issues))
        tickets = load_snapshot_tickets(path)

        config = SelectionConfig(
            size=5,
            current_release="2.1.0",
            target_key="RHDHBUGS-9050",
        )
        as_of = datetime(2026, 12, 9, tzinfo=timezone.utc)
        manifest = build_sample_manifest(tickets, config, as_of, "snapshot")
        # Only the named key, never the batch candidate
        keys = [t["key"] for t in manifest["tickets"]]
        assert keys == ["RHDHBUGS-9050"]

    def test_select_cli_key_conflicts_with_control(self):
        """--key cannot be combined with --control."""
        from bugtriage.run import RunError

        parser = build_parser()
        args = parser.parse_args(
            [
                "select",
                "--source",
                "export",
                "--input",
                "/dev/null",
                "--current-release",
                "2.1.0",
                "--key",
                "RHDHBUGS-9060",
                "--control",
                "RHDHBUGS-9061=test",
            ]
        )
        with pytest.raises(RunError, match="cannot be combined"):
            args.func(args)

    def test_select_cli_key_conflicts_with_all(self):
        """--key cannot be combined with --all."""
        from bugtriage.run import RunError

        parser = build_parser()
        args = parser.parse_args(
            [
                "select",
                "--source",
                "export",
                "--input",
                "/dev/null",
                "--current-release",
                "2.1.0",
                "--key",
                "RHDHBUGS-9070",
                "--all",
            ]
        )
        with pytest.raises(RunError, match="cannot be combined"):
            args.func(args)


# ---------------------------------------------------------------------------
# Named key regression: eligible unlabelled with labelled distractor
# ---------------------------------------------------------------------------


class TestNamedKeyBatchUnchanged:
    """Named key selects only the target; batch candidates stay unchanged."""

    def test_named_key_selects_target_not_distractor(self, tmp_path):
        """An eligible unlabelled issue is selected by name while a labelled
        distractor in the same export is not selected."""
        from datetime import datetime, timezone

        from bugtriage.run import build_sample_manifest

        issues = [
            _synthetic_issue(
                "RHDHBUGS-8001",
                "Target without candidate label",
                labels=[],
                priority={"name": "Major"},
            ),
            _synthetic_issue(
                "RHDHBUGS-8002",
                "Labelled distractor",
                labels=[CANDIDATE_LABEL],
                priority={"name": "Normal"},
            ),
        ]
        path = _write_snapshot(tmp_path, _snapshot_document(*issues))
        tickets = load_snapshot_tickets(path)

        config = SelectionConfig(
            size=5,
            current_release="2.1.0",
            target_key="RHDHBUGS-8001",
        )
        as_of = datetime(2026, 12, 9, tzinfo=timezone.utc)
        manifest = build_sample_manifest(tickets, config, as_of, "snapshot")
        selected_keys = [t["key"] for t in manifest["tickets"]]
        assert selected_keys == ["RHDHBUGS-8001"], "named key must select only the target"
        assert manifest["tickets"][0]["kind"] == "named"

    def test_batch_selection_unchanged_without_key(self, tmp_path):
        """Without --key, the same export produces a batch selection that
        includes the labelled issue and excludes the unlabelled one."""
        from datetime import datetime, timezone

        from bugtriage.run import build_sample_manifest

        issues = [
            _synthetic_issue(
                "RHDHBUGS-8001",
                "Unlabelled issue",
                labels=[],
                priority={"name": "Major"},
            ),
            _synthetic_issue(
                "RHDHBUGS-8002",
                "Labelled distractor",
                labels=[CANDIDATE_LABEL],
                priority={"name": "Normal"},
            ),
        ]
        path = _write_snapshot(tmp_path, _snapshot_document(*issues))
        tickets = load_snapshot_tickets(path)

        config = SelectionConfig(
            size=5,
            current_release="2.1.0",
        )
        as_of = datetime(2026, 12, 9, tzinfo=timezone.utc)
        manifest = build_sample_manifest(tickets, config, as_of, "snapshot")
        selected_keys = [t["key"] for t in manifest["tickets"]]
        assert "RHDHBUGS-8002" in selected_keys, "labelled issue must appear in batch"
        assert "RHDHBUGS-8001" not in selected_keys, "unlabelled issue must not appear in batch"

    def test_one_record_batch_is_not_named(self, tmp_path):
        """A single labelled issue in batch mode (no --key) must produce
        kind='all-open', never kind='named'.  Named intent is explicit,
        not inferred from a one-record batch."""
        from datetime import datetime, timezone

        from bugtriage.run import build_sample_manifest

        issue = _synthetic_issue(
            "RHDHBUGS-8003",
            "Solo batch candidate",
            labels=[CANDIDATE_LABEL],
            priority={"name": "Normal"},
        )
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        tickets = load_snapshot_tickets(path)

        config = SelectionConfig(
            size=5,
            current_release="2.1.0",
            # target_key intentionally unset — batch path
        )
        as_of = datetime(2026, 12, 9, tzinfo=timezone.utc)
        manifest = build_sample_manifest(tickets, config, as_of, "snapshot")
        assert len(manifest["tickets"]) == 1
        assert manifest["tickets"][0]["key"] == "RHDHBUGS-8003"
        assert manifest["tickets"][0]["kind"] == "all-open", (
            "a one-record batch must not be treated as a named selection"
        )


# ---------------------------------------------------------------------------
# Named key regression: missing / ineligible without fallback
# ---------------------------------------------------------------------------


class TestNamedKeyNoFallback:
    """Missing or ineligible named key stops; never falls back to batch."""

    def test_missing_key_fails_without_batch_fallback(self, tmp_path):
        from datetime import datetime, timezone

        issue = _synthetic_issue(
            "RHDHBUGS-8010",
            "Present issue",
            labels=[CANDIDATE_LABEL],
        )
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        tickets = load_snapshot_tickets(path)

        config = SelectionConfig(
            size=5,
            current_release="2.1.0",
            target_key="RHDHBUGS-9999",
        )
        as_of = datetime(2026, 12, 9, tzinfo=timezone.utc)
        with pytest.raises(ValueError, match="not present in the input"):
            select_sample(tickets, config, as_of)

    def test_ineligible_key_fails_without_batch_fallback(self, tmp_path):
        from datetime import datetime, timezone

        issues = [
            _synthetic_issue(
                "RHDHBUGS-8020",
                "Already triaged",
                labels=[TRIAGED_LABEL],
            ),
            _synthetic_issue(
                "RHDHBUGS-8021",
                "Eligible batch candidate",
                labels=[CANDIDATE_LABEL],
            ),
        ]
        path = _write_snapshot(tmp_path, _snapshot_document(*issues))
        tickets = load_snapshot_tickets(path)

        config = SelectionConfig(
            size=5,
            current_release="2.1.0",
            target_key="RHDHBUGS-8020",
        )
        as_of = datetime(2026, 12, 9, tzinfo=timezone.utc)
        with pytest.raises(ValueError, match="not eligible.*triaged"):
            select_sample(tickets, config, as_of)


# ---------------------------------------------------------------------------
# Team field: requested in spec and preserved through the snapshot path
# ---------------------------------------------------------------------------


class TestTeamFieldCoverage:
    """The Team field (customfield_10001) is in SNAPSHOT_REQUIRED_FIELDS
    and preserved through snapshot normalization."""

    def test_team_field_in_required_fields(self):
        assert "customfield_10001" in SNAPSHOT_REQUIRED_FIELDS

    def test_query_spec_includes_team_field(self):
        spec = snapshot_query_spec()
        assert "customfield_10001" in spec["requiredFields"]

    def test_query_spec_key_includes_team_field(self):
        spec = snapshot_query_spec(key="RHDHBUGS-7001")
        assert "customfield_10001" in spec["requiredFields"]

    def test_snapshot_with_team_preserves_team(self, tmp_path):
        """When the snapshot contains the Team field, the ticket's team is
        populated and used by stratum_of."""
        from bugtriage.selection import stratum_of

        issue = _synthetic_issue("RHDHBUGS-7010", "Issue with team data")
        issue["fields"]["customfield_10001"] = {
            "id": "team-id-123",
            "title": "RHDH Plugins",
        }
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        tickets = load_snapshot_tickets(path)
        assert tickets[0].team == "RHDH Plugins"
        assert stratum_of(tickets[0]) == "RHDH Plugins"

    def test_snapshot_with_directory_team_shape(self, tmp_path):
        """The full Atlassian Teams directory shape is parsed via the
        title key (the #265 fix)."""
        issue = _synthetic_issue("RHDHBUGS-7011", "Directory team shape")
        issue["fields"]["customfield_10001"] = {
            "avatarUrl": "https://example.invalid/avatar.svg",
            "id": "synthetic-team-id-install-001",
            "isShared": True,
            "isVerified": False,
            "isVisible": True,
            "name": "RHDH Install",
            "title": "RHDH Install",
        }
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        tickets = load_snapshot_tickets(path)
        assert tickets[0].team == "RHDH Install"

    def test_snapshot_without_team_field_records_coverage_gap(self, tmp_path):
        """When customfield_10001 is absent, the provenance records the
        gap so routing proposals know the team was not fetched."""
        issue = _synthetic_issue("RHDHBUGS-7012", "No team field")
        # Ensure the field is not present
        assert "customfield_10001" not in issue["fields"]
        assert "team" not in issue["fields"]
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        result = load_snapshot_export(path)
        assert result["provenance"]["teamFieldCoverage"] == "absent"

    def test_snapshot_with_team_field_complete_coverage(self, tmp_path):
        """When customfield_10001 is present for all issues, coverage
        is complete."""
        issue = _synthetic_issue("RHDHBUGS-7013", "Has team")
        issue["fields"]["customfield_10001"] = {"title": "RHDH Core"}
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        result = load_snapshot_export(path)
        assert result["provenance"]["teamFieldCoverage"] == "complete"

    def test_explicitly_null_team_counts_as_fetched(self, tmp_path):
        """When customfield_10001 is present but null (fetched and empty),
        teamFieldCoverage is 'complete' — the field was read, it just has
        no value.  This is distinct from the field being entirely absent."""
        issue = _synthetic_issue("RHDHBUGS-7015", "Team fetched but null")
        issue["fields"]["customfield_10001"] = None
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        result = load_snapshot_export(path)
        # The key is present in the payload even though the value is None,
        # so the loader recognises the field as fetched.
        assert result["provenance"]["teamFieldCoverage"] == "complete"
        # The ticket's team is still empty string — but this time the
        # provenance tells downstream that the field was actually read.
        tickets = load_snapshot_tickets(path)
        assert tickets[0].team == ""

    def test_mixed_snapshot_partial_team_coverage(self, tmp_path):
        """A snapshot where one issue carries customfield_10001 and
        another does not must report teamFieldCoverage='partial'."""
        issue_with_team = _synthetic_issue("RHDHBUGS-7016", "Has team")
        issue_with_team["fields"]["customfield_10001"] = {"title": "RHDH Core"}
        issue_without_team = _synthetic_issue("RHDHBUGS-7017", "No team field")
        # Confirm the second issue truly lacks the key
        assert "customfield_10001" not in issue_without_team["fields"]
        path = _write_snapshot(tmp_path, _snapshot_document(issue_with_team, issue_without_team))
        result = load_snapshot_export(path)
        assert result["provenance"]["teamFieldCoverage"] == "partial"

    def test_missing_team_not_mistaken_for_unassigned_routing(self, tmp_path):
        """When the Team field is not fetched, the per-ticket read_gaps
        mark the team as unknown — not confirmed unassigned — so that
        downstream never proposes a Team update from missing evidence."""
        from bugtriage.selection import stratum_of

        # Issue with components but no team field
        issue = _synthetic_issue("RHDHBUGS-7014", "No team, has components")
        assert "customfield_10001" not in issue["fields"]
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        tickets = load_snapshot_tickets(path)
        # stratum_of falls to component
        assert tickets[0].team == ""
        assert stratum_of(tickets[0]) == "UI"  # from the fixture components
        # Per-ticket gap distinguishes unknown from unassigned
        assert any("unknown, not confirmed unassigned" in g for g in tickets[0].read_gaps)
        # Aggregate provenance also records the gap
        result = load_snapshot_export(path)
        assert result["provenance"]["teamFieldCoverage"] != "complete"

    def test_null_team_has_no_unknown_gap(self, tmp_path):
        """Explicit null means the field was fetched and has no value —
        the team IS confirmed unassigned, so no 'unknown' gap is recorded."""
        issue = _synthetic_issue("RHDHBUGS-7018", "Null team")
        issue["fields"]["customfield_10001"] = None
        path = _write_snapshot(tmp_path, _snapshot_document(issue))
        tickets = load_snapshot_tickets(path)
        assert tickets[0].team == ""
        # The snapshot-specific "unknown, not confirmed unassigned" gap
        # must NOT appear — explicit null means genuinely unassigned.
        assert not any("unknown, not confirmed unassigned" in g for g in tickets[0].read_gaps)

    def test_mixed_snapshot_per_ticket_gaps(self, tmp_path):
        """In a mixed snapshot, only the issue missing the team field
        gets a per-ticket 'unknown' gap; the one with an assigned team
        does not."""
        assigned = _synthetic_issue("RHDHBUGS-7019", "Has team")
        assigned["fields"]["customfield_10001"] = {"title": "RHDH Core"}
        missing = _synthetic_issue("RHDHBUGS-7020", "No team field")
        assert "customfield_10001" not in missing["fields"]
        path = _write_snapshot(tmp_path, _snapshot_document(assigned, missing))
        tickets = load_snapshot_tickets(path)
        # Assigned issue — no unknown gap
        assert tickets[0].team == "RHDH Core"
        assert not any("unknown, not confirmed unassigned" in g for g in tickets[0].read_gaps)
        # Missing issue — gap recorded
        assert tickets[1].team == ""
        assert any("unknown, not confirmed unassigned" in g for g in tickets[1].read_gaps)


# ---------------------------------------------------------------------------
# Snapshot flow: no live Jira in the full pipeline
# ---------------------------------------------------------------------------


class TestSnapshotFlowNoLiveJira:
    """The snapshot pipeline never calls live Jira, with or without a
    backlog, through the actual CLI command paths."""

    @mock.patch("bugtriage.jira._run_acli")
    def test_full_snapshot_flow_without_backlog(self, mock_acli, tmp_path):
        """fetch --snapshot + select: no acli call at any point."""
        issues = [
            _synthetic_issue(
                "RHDHBUGS-6001",
                "Snapshot flow test A",
                labels=[CANDIDATE_LABEL],
                priority={"name": "Major"},
            ),
            _synthetic_issue(
                "RHDHBUGS-6002",
                "Snapshot flow test B",
                labels=[CANDIDATE_LABEL],
                priority={"name": "Normal"},
            ),
        ]
        snapshot_path = _write_snapshot(tmp_path, _snapshot_document(*issues), name="snap.json")
        export_path = str(tmp_path / "export.json")

        parser = build_parser()

        # Step 1: query --json (no acli)
        args = parser.parse_args(["query", "--json"])
        assert args.func(args) == 0
        mock_acli.assert_not_called()

        # Step 2: fetch --snapshot (no acli)
        args = parser.parse_args(
            [
                "fetch",
                "--snapshot",
                snapshot_path,
                "--out",
                export_path,
            ]
        )
        assert args.func(args) == 0
        mock_acli.assert_not_called()

        # Step 3: select (no acli)
        sample_path = str(tmp_path / "sample.json")
        args = parser.parse_args(
            [
                "select",
                "--source",
                "export",
                "--input",
                export_path,
                "--current-release",
                "2.1.0",
                "--out",
                sample_path,
                "--json",
            ]
        )
        assert args.func(args) == 0
        mock_acli.assert_not_called()

        # Verify the selection
        sample = json.loads(Path(sample_path).read_text())
        assert sample["eligibleCount"] == 2
        assert len(sample["tickets"]) == 2

    @mock.patch("bugtriage.jira._run_acli")
    def test_full_snapshot_flow_with_backlog(self, mock_acli, tmp_path):
        """fetch --snapshot + backlog --snapshot + select: no acli call."""
        candidate = _synthetic_issue(
            "RHDHBUGS-6010",
            "Candidate for triage",
            labels=[CANDIDATE_LABEL],
        )
        backlog_issue = _synthetic_issue(
            "RHDHBUGS-6011",
            "Backlog comparison issue",
            labels=[],
        )
        snap_path = _write_snapshot(tmp_path, _snapshot_document(candidate), name="snap.json")
        backlog_snap_path = _write_snapshot(
            tmp_path, _snapshot_document(backlog_issue), name="backlog-snap.json"
        )

        parser = build_parser()

        # fetch --snapshot
        export_path = str(tmp_path / "export.json")
        args = parser.parse_args(
            [
                "fetch",
                "--snapshot",
                snap_path,
                "--out",
                export_path,
            ]
        )
        assert args.func(args) == 0

        # backlog --snapshot
        backlog_path = str(tmp_path / "backlog.json")
        args = parser.parse_args(
            [
                "backlog",
                "--snapshot",
                backlog_snap_path,
                "--out",
                backlog_path,
            ]
        )
        assert args.func(args) == 0

        # select
        sample_path = str(tmp_path / "sample.json")
        args = parser.parse_args(
            [
                "select",
                "--source",
                "export",
                "--input",
                export_path,
                "--current-release",
                "2.1.0",
                "--out",
                sample_path,
            ]
        )
        assert args.func(args) == 0

        mock_acli.assert_not_called()
        sample = json.loads(Path(sample_path).read_text())
        assert sample["eligibleCount"] == 1

    @mock.patch("bugtriage.jira._run_acli")
    def test_snapshot_named_key_flow(self, mock_acli, tmp_path):
        """Named key snapshot flow: query --key + fetch --snapshot +
        select --key — never calls acli."""
        target = _synthetic_issue(
            "RHDHBUGS-6020",
            "Named target",
            labels=[],
        )
        distractor = _synthetic_issue(
            "RHDHBUGS-6021",
            "Labelled distractor",
            labels=[CANDIDATE_LABEL],
        )
        snap_path = _write_snapshot(
            tmp_path, _snapshot_document(target, distractor), name="snap.json"
        )

        parser = build_parser()

        # query --key
        args = parser.parse_args(
            [
                "query",
                "--key",
                "RHDHBUGS-6020",
                "--json",
            ]
        )
        assert args.func(args) == 0
        mock_acli.assert_not_called()

        # fetch --snapshot
        export_path = str(tmp_path / "export.json")
        args = parser.parse_args(
            [
                "fetch",
                "--snapshot",
                snap_path,
                "--out",
                export_path,
            ]
        )
        assert args.func(args) == 0

        # select --key
        sample_path = str(tmp_path / "sample.json")
        args = parser.parse_args(
            [
                "select",
                "--source",
                "export",
                "--input",
                export_path,
                "--current-release",
                "2.1.0",
                "--key",
                "RHDHBUGS-6020",
                "--out",
                sample_path,
                "--json",
            ]
        )
        assert args.func(args) == 0

        mock_acli.assert_not_called()
        sample = json.loads(Path(sample_path).read_text())
        assert len(sample["tickets"]) == 1
        assert sample["tickets"][0]["key"] == "RHDHBUGS-6020"
        assert sample["tickets"][0]["kind"] == "named"


# ---------------------------------------------------------------------------
# End-to-end CLI pipeline: snapshot → fetch → select → run → packets
# ---------------------------------------------------------------------------

RELEASE_EVIDENCE = (
    "https://docs.redhat.com/en/documentation/red_hat_developer_hub/2.1/html/release_notes/"
)


def _assessment(key, verdict="unclear"):
    """Minimal assessment that passes run without --require-investigation."""
    return {
        "key": key,
        "verdict": verdict,
        "evidence": [],
    }


class TestSnapshotEndToEndPipeline:
    """Execute the documented CLI sequence through real handlers with
    synthetic non-security input, Jira/forge mocked, and assert on the
    actual run output — not the loader objects.

    Three issues exercise three team field states:
      - RHDHBUGS-4001: customfield_10001 with a usable value  → assigned
      - RHDHBUGS-4002: customfield_10001 absent                → unknown
      - RHDHBUGS-4003: customfield_10001 explicitly null        → unassigned
    """

    @staticmethod
    def _make_issues():
        assigned = _synthetic_issue("RHDHBUGS-4001", "Assigned team bug")
        assigned["fields"]["customfield_10001"] = {"title": "RHDH Core"}

        missing = _synthetic_issue("RHDHBUGS-4002", "No team field bug")
        # customfield_10001 is intentionally absent

        null_team = _synthetic_issue("RHDHBUGS-4003", "Null team bug")
        null_team["fields"]["customfield_10001"] = None

        # Unreadable: present with a dict that has only an id — as_name
        # returns "" because none of name/value/displayName/key/title
        # has a nonempty string.
        unreadable = _synthetic_issue("RHDHBUGS-4004", "Unreadable team bug")
        unreadable["fields"]["customfield_10001"] = {
            "id": "synthetic-opaque-id-only",
            "isShared": False,
        }

        return [assigned, missing, null_team, unreadable]

    @staticmethod
    def _make_backlog_issue():
        return _synthetic_issue("RHDHBUGS-4099", "Backlog comparison entry", labels=[])

    @mock.patch("bugtriage.jira._run_acli")
    @mock.patch("bugtriage.forge._run_gh")
    @pytest.mark.parametrize("with_backlog", [True, False], ids=["backlog", "no-backlog"])
    def test_snapshot_pipeline_team_gaps_and_backlog_effect(
        self, mock_gh, mock_acli, tmp_path, with_backlog
    ):
        """Full pipeline: fetch → select → collect → brief → run.
        Assert per-ticket team gaps appear in the actual packet output,
        and a supplied backlog changes the corpus size in the audit."""
        issues = self._make_issues()
        snap_path = _write_snapshot(tmp_path, _snapshot_document(*issues), name="snap.json")

        parser = build_parser()

        # 1. fetch --snapshot
        export_path = str(tmp_path / "export.json")
        args = parser.parse_args(["fetch", "--snapshot", snap_path, "--out", export_path])
        assert args.func(args) == 0

        # 2. select (batch, all three eligible)
        sample_path = str(tmp_path / "sample.json")
        args = parser.parse_args(
            [
                "select",
                "--source",
                "export",
                "--input",
                export_path,
                "--current-release",
                "2.1.0",
                "--out",
                sample_path,
                "--all",
            ]
        )
        assert args.func(args) == 0

        # 3. backlog (optional)
        backlog_path = ""
        if with_backlog:
            bl_snap = _write_snapshot(
                tmp_path,
                _snapshot_document(self._make_backlog_issue()),
                name="bl-snap.json",
            )
            backlog_path = str(tmp_path / "backlog.json")
            args = parser.parse_args(
                [
                    "backlog",
                    "--snapshot",
                    bl_snap,
                    "--out",
                    backlog_path,
                ]
            )
            assert args.func(args) == 0

        # 4. collect (offline only, threading backlog when available)
        evidence_dir = str(tmp_path / "evidence")
        collect_args = [
            "collect",
            "--input",
            export_path,
            "--sample",
            sample_path,
            "--out",
            evidence_dir,
        ]
        if backlog_path:
            collect_args.extend(["--backlog", backlog_path])
        args = parser.parse_args(collect_args)
        assert args.func(args) == 0

        # 5. brief (threading evidence)
        briefs_dir = str(tmp_path / "briefs")
        args = parser.parse_args(
            [
                "brief",
                "--input",
                export_path,
                "--sample",
                sample_path,
                "--evidence",
                evidence_dir,
                "--out",
                briefs_dir,
            ]
        )
        assert args.func(args) == 0

        # 6. template + minimal assessments
        assessments_dir = str(tmp_path / "assessments")
        args = parser.parse_args(
            [
                "template",
                "--sample",
                sample_path,
                "--out",
                assessments_dir,
            ]
        )
        assert args.func(args) == 0
        for key in ("RHDHBUGS-4001", "RHDHBUGS-4002", "RHDHBUGS-4003", "RHDHBUGS-4004"):
            (Path(assessments_dir) / f"{key}.json").write_text(
                json.dumps(_assessment(key)), encoding="utf-8"
            )

        # 7. run — threading backlog and evidence
        review_dir = str(tmp_path / "review")
        run_args = [
            "run",
            "--input",
            export_path,
            "--sample",
            sample_path,
            "--assessments",
            assessments_dir,
            "--evidence",
            evidence_dir,
            "--out",
            review_dir,
            "--current-release",
            "2.1.0",
            "--release-evidence",
            RELEASE_EVIDENCE,
        ]
        if backlog_path:
            run_args.extend(["--backlog", backlog_path])
        args = parser.parse_args(run_args)
        assert args.func(args) == 0

        # -- Assertions on the actual serialized output --
        packets_path = Path(review_dir) / "01-triage" / "audit" / "packets.json"
        assert packets_path.is_file()
        packets_doc = json.loads(packets_path.read_text())
        packets_by_key = {p["key"]: p for p in packets_doc["packets"]}

        # Team assigned → no unknown-team gap
        assert not any(
            "unknown, not confirmed unassigned" in g
            for g in packets_by_key["RHDHBUGS-4001"]["gaps"]
        ), "assigned team must not have an unknown-team gap"

        # Team absent → gap present in packet output
        assert any(
            "unknown, not confirmed unassigned" in g
            for g in packets_by_key["RHDHBUGS-4002"]["gaps"]
        ), "absent team field must produce unknown-team gap in packet"

        # Team explicit null → no unknown-team gap
        assert not any(
            "unknown, not confirmed unassigned" in g
            for g in packets_by_key["RHDHBUGS-4003"]["gaps"]
        ), "explicit null team must not have an unknown-team gap"

        # Team unreadable (dict with only id, no name/title) → gap
        assert any(
            "unknown, not confirmed unassigned" in g
            for g in packets_by_key["RHDHBUGS-4004"]["gaps"]
        ), "unreadable team field must produce unknown-team gap in packet"

        # Backlog effect: corpus size changes when backlog is supplied
        meta = packets_doc["meta"]
        if with_backlog:
            # 4 export issues + 1 backlog issue = at least 5
            assert meta["coverage"]["corpusIssues"] >= 5
        else:
            # Only the 4 export issues
            assert meta["coverage"]["corpusIssues"] == 4

        # Verify all output files are local
        assert (Path(review_dir) / "START-HERE.md").is_file()
        assert (Path(review_dir) / "01-triage" / "comments").is_dir()

        # 8. Exercise finish with minimal valid result rows.
        #    Each row needs an evidence file path relative to the results
        #    file's parent directory.
        results_dir = tmp_path / "followthrough"
        results_dir.mkdir()
        results = []
        for key in packets_by_key:
            evidence_file = results_dir / f"{key}.txt"
            evidence_file.write_text(f"Synthetic offline evidence for {key}.\n", encoding="utf-8")
            results.append(
                {
                    "key": key,
                    "stage": "blocked",
                    "finding": "synthetic test finding",
                    "verification": "offline fixture",
                    "next": "human review",
                    "blocker": "synthetic test — no live check available",
                    "evidence": f"{key}.txt",
                }
            )
        results_path = str(results_dir / "results.json")
        Path(results_path).write_text(json.dumps(results), encoding="utf-8")
        args = parser.parse_args(["finish", "--input", results_path, "--out", review_dir])
        assert args.func(args) == 0
        # finish rebuilds START-HERE.md with outcomes
        start_here = (Path(review_dir) / "START-HERE.md").read_text()
        assert "RHDHBUGS-4001" in start_here

        # No live Jira or forge calls
        mock_acli.assert_not_called()
        mock_gh.assert_not_called()
