"""Tests for the post-run metrics harvest."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SKILL_ROOT = PROJECT_ROOT / "skills" / "jira" / "rhdh-bug-triage"
SCRIPTS = SKILL_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from bugtriage.comments import (  # noqa: E402
    ATTRIBUTION,
    MARKER_RE,
    METRICS_POINTER_RE,
    comment_footer,
    metrics_receipt_name,
)
from bugtriage.metrics import (  # noqa: E402
    MetricsError,
    attach_receipts,
    classify,
    harvest_run,
)

HASH = "e5b4a180db34f751ff2e4a4331ee472c8fb5e88d23cad7e4d1d623fd1b794506"


@pytest.mark.parametrize(
    "tool,command,op,skill,target",
    [
        (
            "shell",
            "gh api repos/redhat-developer/rhdh-plugins/commits?path=workspaces/li",
            "github-read",
            "rhdh-forge",
            "redhat-developer/rhdh-plugins",
        ),
        (
            "shell",
            "gh api repos/redhat-developer/rhdh/releases/tags/2.1.0 --jq '{name'",
            "github-read",
            "rhdh-context",
            "redhat-developer/rhdh",
        ),
        (
            "shell",
            'gh api "repos/redhat-developer/rhdh-plugins/tags?per_page=100" --jq',
            "github-read",
            "rhdh-context",
            "redhat-developer/rhdh-plugins",
        ),
        (
            "shell",
            "acli jira workitem view RHDHBUGS-2936 --json --fields '*all'",
            "jira-read",
            "rhdh-jira-api",
            "RHDHBUGS-2936",
        ),
        (
            "execute",
            "const r = await tools.atlassian.jira_search({jql: `key = RHDHBUGS-3050`})",
            "jira-read",
            "rhdh-jira-api",
            "RHDHBUGS-3050",
        ),
        (
            "shell",
            "cat /tmp/opencode/triage-test/assessments/RHDHBUGS-3050.json | head -60",
            "run-artifacts",
            "rhdh-bug-triage",
            "/tmp/opencode/triage-test/assessments/RHDHBUGS-3050.json",
        ),
        (
            "shell",
            "grep -rn priority /home/u/.config/opencode/skills/rhdh-bug-triage/references/x.md",
            "skill-docs-read",
            "rhdh-bug-triage",
            "rhdh-bug-triage",
        ),
        (
            "shell",
            'cd /tmp/opencode/lsstack && grep -rn "class ErrorStreamPayload" src',
            "code-search",
            "rhdh-bug-triage",
            "lsstack",
        ),
        (
            "shell",
            "cd /tmp/opencode && rm -rf ls110 && mkdir ls110 && cd ls110 && git init -q",
            "scratch-setup",
            "rhdh-bug-triage",
            "ls110",
        ),
        (
            "webfetch",
            "https://docs.redhat.com/en/documentation/red_hat_developer_hub/2.1",
            "web-read",
            "rhdh-context",
            "docs.redhat.com",
        ),
        ("skill", "", "skill-invoke", "rhdh-bug-triage", "skill-invocation"),
    ],
)
def test_classify(tool, command, op, skill, target):
    record = classify(tool, command)
    assert record.op == op
    assert record.skill == skill
    assert record.target == target


def _build_store(path: Path) -> str:
    """One session: one 10s turn holding a 3s forge call and a 1s core call."""
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        create table session_v2 (id text primary key, title text,
            tokens_input int, tokens_output int, tokens_cache_read int,
            tokens_cache_write int, time_created int, time_updated int);
        create table session_message (id text primary key, session_id text,
            type text, seq int, time_created int, time_updated int, data text);
        create table session_part (message_id text, session_id text,
            ordinal int, type text, call_id text, time_created int,
            time_updated int, data text,
            primary key (message_id, ordinal));
        """
    )
    conn.execute(
        "insert into session_v2 values (?,?,?,?,?,?,?,?)",
        ("ses_test1", "Investigate TEST-1", 500, 50, 5000, 0, 0, 10000),
    )
    conn.execute(
        "insert into session_message values (?,?,?,?,?,?,?)",
        (
            "msg_test1",
            "ses_test1",
            "assistant",
            1,
            0,
            10000,
            json.dumps({"time": {"created": 0, "completed": 10000}, "tokens": {"input": 500}}),
        ),
    )
    parts = [
        (
            "msg_test1",
            0,
            {
                "name": "shell",
                "state": {
                    "status": "completed",
                    "input": {"command": "gh api repos/example/demo/contents/src"},
                },
            },
            {"created": 100, "ran": 200, "completed": 3200},
        ),
        (
            "msg_test1",
            1,
            {
                "name": "shell",
                "state": {"status": "completed", "input": {"command": "mkdir scratch"}},
            },
            {"created": 4000, "ran": 4100, "completed": 5100},
        ),
    ]
    for message_id, ordinal, body, times in parts:
        conn.execute(
            "insert into session_part values (?,?,?,?,?,?,?,?)",
            (
                message_id,
                "ses_test1",
                ordinal,
                "tool",
                f"call_{ordinal}",
                times["created"],
                times["completed"],
                json.dumps(
                    {"type": "tool", "name": body["name"], "state": body["state"], "time": times}
                ),
            ),
        )
    conn.commit()
    conn.close()
    return str(path)


def _write_run(root: Path) -> None:
    audit = root / "01-triage" / "audit"
    (audit / "metrics").mkdir(parents=True)
    (audit / "packets.json").write_text(
        json.dumps(
            {
                "schemaVersion": 3,
                "generatedAt": "2026-12-04T10:00:00Z",
                "packets": [
                    {
                        "key": "TEST-1",
                        "verdict": "still_valid",
                        "confidence": 0.9,
                        "confidenceBasis": ["best evidence weight: 0.90"],
                        "storyPoints": None,
                        "storyPointsSuggestion": None,
                        "validation": {"method": "runtime", "result": "reached"},
                        "commentPlan": {
                            "reference": f"rhdh-bug-triage:v1:{HASH}",
                        },
                    },
                    {
                        "key": "TEST-2",
                        "verdict": "unclear",
                        "confidence": 0.0,
                        "confidenceBasis": [],
                        "validation": {},
                    },
                ],
            }
        )
    )
    (audit / "metrics" / "ledger.jsonl").write_text(
        json.dumps({"event": "bug.start", "key": "TEST-1", "session": "ses_test1"}) + "\n"
    )


def test_harvest_end_to_end(tmp_path):
    db = _build_store(tmp_path / "store.db")
    run_root = tmp_path / "review"
    _write_run(run_root)

    rollup = harvest_run(run_root=str(run_root), db_path=db)

    assert rollup["bugs"] == 2
    assert rollup["errors"] == []

    receipt = json.loads((run_root / "01-triage" / "audit" / "metrics" / "TEST-1.json").read_text())
    assert receipt["recordSource"] == "ledger"
    assert receipt["turns"]["count"] == 1
    assert receipt["tokens"] == {"input": 500, "output": 50, "cacheRead": 5000, "cacheWrite": 0}
    timing = receipt["timing"]
    assert timing["wallMs"] == 10000
    assert timing["toolMs"] == 4000
    assert timing["toolQueueMs"] == 200
    assert (
        timing["idleMs"] + timing["modelMs"] + timing["toolMs"] + timing["toolQueueMs"]
        == timing["wallMs"]
    )
    skills = receipt["skills"]
    assert skills["rhdh-forge"]["calls"] == 1
    assert skills["rhdh-forge"]["turns"] == 1
    assert skills["rhdh-bug-triage"]["calls"] == 1
    assert skills["rhdh-bug-triage"]["turns"] == 0
    forge_target = skills["rhdh-forge"]["targets"]["example/demo"]
    assert forge_target["calls"][0]["ms"] == 3000
    assert receipt["verification"]["runtimeRequired"] is True
    assert receipt["verdict"] == "still_valid"
    assert receipt["estimate"]["confidence"] == 0.9
    assert receipt["attachmentName"] == "TEST-1-triage-metrics.json"

    sanitized = json.loads(
        (run_root / "01-triage" / "audit" / "metrics" / receipt["attachmentName"]).read_text()
    )
    blob = json.dumps(sanitized)
    assert "what" not in blob
    assert "sessions" not in blob
    assert "ses_test" not in blob
    assert "expectedButNotSeen" not in blob

    only_packets = json.loads(
        (run_root / "01-triage" / "audit" / "metrics" / "TEST-2.json").read_text()
    )
    assert only_packets["recordSource"] == "packets-only"
    assert only_packets["verdict"] == "unclear"
    assert only_packets["expectedButNotSeen"]


def test_harvest_requires_existing_run_root(tmp_path):
    with pytest.raises(MetricsError):
        harvest_run(run_root=str(tmp_path / "missing"), db_path=str(tmp_path / "x.db"))


class _FakeResponse:
    def __init__(self, status, body):
        self.status = status
        self._body = json.dumps(body).encode() if not isinstance(body, bytes) else body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_attach_receipts_uploads_and_verifies(tmp_path):
    db = _build_store(tmp_path / "store.db")
    run_root = tmp_path / "review"
    _write_run(run_root)
    harvest_run(run_root=str(run_root), db_path=db)

    uploads = []
    uploaded = set()

    def fake_opener(req, timeout=60):
        url = req.full_url
        if url.endswith("/attachments"):
            uploads.append((url, req.data, dict(req.header_items())))
            key = url.rsplit("/issue/", 1)[1].split("/")[0]
            uploaded.add(key)
            return _FakeResponse(200, [{"filename": f"{key}-triage-metrics.json"}])
        if "fields=attachment" in url:
            key = url.rsplit("/issue/", 1)[1].split("?")[0]
            names = [{"filename": "screenshot.png"}]
            if key in uploaded:
                names.append({"filename": f"{key}-triage-metrics.json"})
            return _FakeResponse(200, {"fields": {"attachment": names}})
        raise AssertionError("unexpected request: " + url)

    results = attach_receipts(
        str(run_root),
        site="stage-redhat.atlassian.net",
        email="user@example.com",
        token="tok",
        opener=fake_opener,
    )
    assert len(results) == 2 and all("error" not in r for r in results)
    by_key = {r["key"]: r for r in results}
    assert by_key["TEST-1"]["file"] == "TEST-1-triage-metrics.json"
    assert by_key["TEST-1"]["verified"] is True
    # the upload carried the sanitized file content and auth headers
    url, body, headers = uploads[0]
    assert url == "https://stage-redhat.atlassian.net/rest/api/3/issue/TEST-1/attachments"
    assert b"TEST-1-triage-metrics.json" in body
    assert any(name.lower() == "authorization" for name in headers)
    # the delivery record notes the verified write
    record = json.loads((run_root / "01-triage" / "audit" / "delivery.json").read_text())
    assert record["attachments"][0]["key"] == "TEST-1"
    assert record["attachments"][0]["verified"] is True


def test_attach_receipts_records_readback_failure(tmp_path):
    db = _build_store(tmp_path / "store.db")
    run_root = tmp_path / "review"
    _write_run(run_root)
    harvest_run(run_root=str(run_root), db_path=db)

    def fake_opener(req, timeout=60):
        if req.full_url.endswith("/attachments"):
            return _FakeResponse(200, [{"filename": "TEST-1-triage-metrics.json"}])
        return _FakeResponse(200, {"fields": {"attachment": [{"filename": "other.png"}]}})

    results = attach_receipts(
        str(run_root), site="s.example.com", email="u", token="t", opener=fake_opener
    )
    assert results[0]["error"] == "attachment not visible on readback"
    assert not (run_root / "01-triage" / "audit" / "delivery.json").exists()


def test_attach_receipts_skips_already_attached(tmp_path):
    db = _build_store(tmp_path / "store.db")
    run_root = tmp_path / "review"
    _write_run(run_root)
    harvest_run(run_root=str(run_root), db_path=db)

    def fake_opener(req, timeout=60):
        url = req.full_url
        assert not url.endswith("/attachments"), "must not re-upload an attached receipt"
        key = url.rsplit("/issue/", 1)[1].split("?")[0]
        return _FakeResponse(
            200,
            {"fields": {"attachment": [{"filename": f"{key}-triage-metrics.json"}]}},
        )

    results = attach_receipts(
        str(run_root), site="s.example.com", email="u", token="t", opener=fake_opener
    )
    assert all(r.get("alreadyAttached") for r in results), results


def test_attach_receipts_skips_legacy_dated_receipt(tmp_path):
    """One receipt per bug: an earlier delivery's dated name still counts."""
    db = _build_store(tmp_path / "store.db")
    run_root = tmp_path / "review"
    _write_run(run_root)
    harvest_run(run_root=str(run_root), db_path=db)

    def fake_opener(req, timeout=60):
        url = req.full_url
        assert not url.endswith("/attachments"), "must not attach a second receipt"
        key = url.rsplit("/issue/", 1)[1].split("?")[0]
        return _FakeResponse(
            200,
            {"fields": {"attachment": [{"filename": f"{key}-triage-metrics-2026-11-30.json"}]}},
        )

    results = attach_receipts(
        str(run_root), site="s.example.com", email="u", token="t", opener=fake_opener
    )
    by_key = {r["key"]: r for r in results}
    assert by_key["TEST-1"]["alreadyAttached"] is True
    assert by_key["TEST-1"]["file"] == "TEST-1-triage-metrics-2026-11-30.json"
    assert by_key["TEST-1"]["requestedName"] == "TEST-1-triage-metrics.json"


def test_harvest_rewrites_sanitized_receipt_per_bug(tmp_path):
    """A re-harvest overwrites the sanitized copy instead of adding files."""
    db = _build_store(tmp_path / "store.db")
    run_root = tmp_path / "review"
    _write_run(run_root)
    harvest_run(run_root=str(run_root), db_path=db)

    packets_path = run_root / "01-triage" / "audit" / "packets.json"
    packets = json.loads(packets_path.read_text())
    packets["generatedAt"] = "2026-12-09T10:00:00Z"
    packets_path.write_text(json.dumps(packets))
    harvest_run(run_root=str(run_root), db_path=db)

    metrics_dir = run_root / "01-triage" / "audit" / "metrics"
    sanitized = sorted(item.name for item in metrics_dir.glob("*-triage-metrics*.json"))
    assert sanitized == ["TEST-1-triage-metrics.json", "TEST-2-triage-metrics.json"]


def test_attach_receipts_requires_credentials(tmp_path, monkeypatch):
    for name in ("JIRA_SITE", "JIRA_EMAIL", "JIRA_API_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(MetricsError):
        attach_receipts(str(tmp_path))


def test_comment_footer_with_metrics_pointer():
    name = metrics_receipt_name("TEST-1")
    assert name == "TEST-1-triage-metrics.json"
    footer = comment_footer(f"rhdh-bug-triage:v1:{HASH}", name)
    lines = footer.split("  \n")
    assert lines[0] == ATTRIBUTION
    assert lines[1] == f"Triage metrics: `{name}`"
    assert lines[2] == f"`v1:{HASH}`"
    # The marker must be detectable with and without the pointer line.
    assert MARKER_RE.search(footer).group(1) == HASH
    assert MARKER_RE.search(comment_footer(f"rhdh-bug-triage:v1:{HASH}")).group(1) == HASH
    # Stripping the pointer restores the unsigned body for comparison.
    assert METRICS_POINTER_RE.sub("", footer, count=1) == comment_footer(
        f"rhdh-bug-triage:v1:{HASH}"
    )
