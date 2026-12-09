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
from bugtriage.model import CANDIDATE_LABEL  # noqa: E402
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
