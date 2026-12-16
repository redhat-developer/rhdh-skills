"""Tests for the post-run metrics harvest."""

from __future__ import annotations

import json
import sqlite3
import sys
import urllib.error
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
    _project_chai_skills,
    _read_chai_metrics,
    _receipts_equivalent,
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
    assert only_packets["timing"] is None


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


# -- _record_delivery: latest verification wins --


def test_record_delivery_replaces_prior_verified_entry(tmp_path):
    """An entry per (key, file): a later verification replaces an earlier
    one, so a receipt that stops matching this run's harvest cannot stay
    marked verified from a previous delivery."""
    from bugtriage.metrics import _record_delivery

    _record_delivery(
        tmp_path, {"key": "TEST-1", "file": "TEST-1-triage-metrics.json", "verified": True}
    )
    _record_delivery(
        tmp_path,
        {"key": "TEST-1", "file": "TEST-1-triage-metrics.json", "verified": False, "note": "stale"},
    )
    document = json.loads((tmp_path / "01-triage" / "audit" / "delivery.json").read_text())
    assert len(document["attachments"]) == 1
    assert document["attachments"][0]["verified"] is False


# -- _receipts_equivalent: content comparison for attachment reuse --


def test_receipts_equivalent_ignores_harvest_bookkeeping_only():
    base = {
        "issueKey": "TEST-1",
        "verdict": "still_valid",
        "estimate": {"storyPoints": 2},
        "batchId": "review",
        "generatedAt": "2026-12-16T00:00:00Z",
    }
    same = {**base, "batchId": "older-run", "generatedAt": "2000-01-01T00:00:00Z"}
    assert _receipts_equivalent(json.dumps(base).encode(), json.dumps(same).encode())
    different = {**base, "verdict": "unclear"}
    assert not _receipts_equivalent(json.dumps(base).encode(), json.dumps(different).encode())
    assert not _receipts_equivalent(b"{", b"{}")
    assert not _receipts_equivalent(json.dumps(base).encode(), b"not json")


def test_attach_receipts_skips_already_attached(tmp_path):
    db = _build_store(tmp_path / "store.db")
    run_root = tmp_path / "review"
    _write_run(run_root)
    harvest_run(run_root=str(run_root), db_path=db)
    served = {}

    def fake_opener(req, timeout=60):
        url = req.full_url
        assert not url.endswith("/attachments"), "must not re-upload an attached receipt"
        if "/attachment/content/" in url:
            return _FakeResponse(200, served[url.rsplit("/", 1)[1]])
        key = url.rsplit("/issue/", 1)[1].split("?")[0]
        served["10001"] = (
            run_root / "01-triage" / "audit" / "metrics" / f"{key}-triage-metrics.json"
        ).read_bytes()
        return _FakeResponse(
            200,
            {"fields": {"attachment": [{"id": "10001", "filename": f"{key}-triage-metrics.json"}]}},
        )

    results = attach_receipts(
        str(run_root), site="s.example.com", email="u", token="t", opener=fake_opener
    )
    assert all(r.get("alreadyAttached") for r in results), results
    assert all(r.get("verified") for r in results), results
    # The verified reuse is recorded so finish can name the receipt.
    delivery = json.loads((run_root / "01-triage" / "audit" / "delivery.json").read_text())
    recorded = {item["key"]: item for item in delivery["attachments"]}
    assert recorded["TEST-1"]["file"] == "TEST-1-triage-metrics.json"
    assert recorded["TEST-1"]["verified"] is True


def test_attach_receipts_reuses_attachment_when_only_harvest_stamp_differs(tmp_path):
    """Idempotent re-delivery: a receipt re-harvested under a new
    ``generatedAt``/``batchId`` is still this run's receipt, so the
    already-attached file stays verified."""
    db = _build_store(tmp_path / "store.db")
    run_root = tmp_path / "review"
    _write_run(run_root)
    harvest_run(run_root=str(run_root), db_path=db)
    remote = {}

    def fake_opener(req, timeout=60):
        url = req.full_url
        assert not url.endswith("/attachments"), "must not re-upload an attached receipt"
        if "/attachment/content/" in url:
            return _FakeResponse(200, remote["bytes"])
        key = url.rsplit("/issue/", 1)[1].split("?")[0]
        served = json.loads(
            (
                run_root / "01-triage" / "audit" / "metrics" / f"{key}-triage-metrics.json"
            ).read_text()
        )
        served["generatedAt"] = "2000-01-01T00:00:00Z"
        served["batchId"] = "older-run"
        remote["bytes"] = json.dumps(served).encode()
        return _FakeResponse(
            200,
            {"fields": {"attachment": [{"id": "10001", "filename": f"{key}-triage-metrics.json"}]}},
        )

    results = attach_receipts(
        str(run_root), site="s.example.com", email="u", token="t", opener=fake_opener
    )
    by_key = {r["key"]: r for r in results}
    assert by_key["TEST-1"]["alreadyAttached"] is True
    assert by_key["TEST-1"]["verified"] is True


def test_attach_receipts_marks_stale_same_name_attachment_unverified(tmp_path):
    """A filename match alone must not put an old receipt in the footer.

    The issue already carries ``KEY-triage-metrics.json`` from an earlier
    triage whose verdict differs. The skip path reads the attachment
    back, sees it is not this run's receipt, and records it unverified —
    so ``finish`` omits the ``Triage metrics:`` pointer.
    """
    db = _build_store(tmp_path / "store.db")
    run_root = tmp_path / "review"
    _write_run(run_root)
    harvest_run(run_root=str(run_root), db_path=db)

    stale = json.loads(
        (run_root / "01-triage" / "audit" / "metrics" / "TEST-1-triage-metrics.json").read_text()
    )
    stale["verdict"] = "unclear"  # the earlier triage reached a different verdict
    stale_bytes = json.dumps(stale).encode()

    def fake_opener(req, timeout=60):
        url = req.full_url
        assert not url.endswith("/attachments"), "must not re-upload an attached receipt"
        if "/attachment/content/" in url:
            return _FakeResponse(200, stale_bytes)
        key = url.rsplit("/issue/", 1)[1].split("?")[0]
        return _FakeResponse(
            200,
            {"fields": {"attachment": [{"id": "10001", "filename": f"{key}-triage-metrics.json"}]}},
        )

    results = attach_receipts(
        str(run_root), site="s.example.com", email="u", token="t", opener=fake_opener
    )
    by_key = {r["key"]: r for r in results}
    assert by_key["TEST-1"]["alreadyAttached"] is True
    assert by_key["TEST-1"]["verified"] is False
    assert "differs" in by_key["TEST-1"]["note"]
    # The unverified record replaces any earlier verified entry, so the
    # footer cannot keep naming a stale receipt.
    delivery = json.loads((run_root / "01-triage" / "audit" / "delivery.json").read_text())
    entries = [item for item in delivery["attachments"] if item["key"] == "TEST-1"]
    assert len(entries) == 1
    assert entries[0]["file"] == "TEST-1-triage-metrics.json"
    assert entries[0]["verified"] is False


def test_attach_receipts_clears_prior_verification_when_attachment_unreadable(tmp_path):
    """An unreadable attachment supersedes an earlier verified record.

    Delivery starts from a receipt an earlier attach verified. The retry
    can read the attachment listing but the content fetch fails (HTTP
    404), so the recorded entry flips to verified: false — which is what
    finish reads when regenerating the footer, so the Triage metrics
    pointer is omitted.
    """
    db = _build_store(tmp_path / "store.db")
    run_root = tmp_path / "review"
    _write_run(run_root)
    harvest_run(run_root=str(run_root), db_path=db)
    metrics_dir = run_root / "01-triage" / "audit" / "metrics"

    def verified_opener(req, timeout=60):
        url = req.full_url
        assert not url.endswith("/attachments"), "must not re-upload an attached receipt"
        if "/attachment/content/" in url:
            return _FakeResponse(200, served[url.rsplit("/", 1)[1]])
        key = url.rsplit("/issue/", 1)[1].split("?")[0]
        served["10001"] = (metrics_dir / f"{key}-triage-metrics.json").read_bytes()
        return _FakeResponse(
            200,
            {"fields": {"attachment": [{"id": "10001", "filename": f"{key}-triage-metrics.json"}]}},
        )

    served = {}
    attach_receipts(
        str(run_root), site="s.example.com", email="u", token="t", opener=verified_opener
    )
    delivery = json.loads((run_root / "01-triage" / "audit" / "delivery.json").read_text())
    entry = next(item for item in delivery["attachments"] if item["key"] == "TEST-1")
    assert entry["verified"] is True  # the earlier delivery verified the receipt

    def unreadable_opener(req, timeout=60):
        url = req.full_url
        assert not url.endswith("/attachments"), "must not re-upload an attached receipt"
        if "/attachment/content/" in url:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        key = url.rsplit("/issue/", 1)[1].split("?")[0]
        return _FakeResponse(
            200,
            {"fields": {"attachment": [{"id": "10001", "filename": f"{key}-triage-metrics.json"}]}},
        )

    results = attach_receipts(
        str(run_root), site="s.example.com", email="u", token="t", opener=unreadable_opener
    )
    by_key = {r["key"]: r for r in results}
    assert "cannot read attached receipt" in by_key["TEST-1"]["error"]
    assert by_key["TEST-1"]["verified"] is False
    delivery = json.loads((run_root / "01-triage" / "audit" / "delivery.json").read_text())
    entries = [item for item in delivery["attachments"] if item["key"] == "TEST-1"]
    assert len(entries) == 1
    assert entries[0]["file"] == "TEST-1-triage-metrics.json"
    assert entries[0]["verified"] is False


def test_attach_receipts_skips_legacy_dated_receipt(tmp_path):
    """One receipt per bug: an earlier delivery's dated name still counts."""
    db = _build_store(tmp_path / "store.db")
    run_root = tmp_path / "review"
    _write_run(run_root)
    harvest_run(run_root=str(run_root), db_path=db)
    served = {}

    def fake_opener(req, timeout=60):
        url = req.full_url
        assert not url.endswith("/attachments"), "must not attach a second receipt"
        if "/attachment/content/" in url:
            return _FakeResponse(200, served[url.rsplit("/", 1)[1]])
        key = url.rsplit("/issue/", 1)[1].split("?")[0]
        served["10001"] = (
            run_root / "01-triage" / "audit" / "metrics" / f"{key}-triage-metrics.json"
        ).read_bytes()
        return _FakeResponse(
            200,
            {
                "fields": {
                    "attachment": [
                        {"id": "10001", "filename": f"{key}-triage-metrics-2026-11-30.json"}
                    ]
                }
            },
        )

    results = attach_receipts(
        str(run_root), site="s.example.com", email="u", token="t", opener=fake_opener
    )
    by_key = {r["key"]: r for r in results}
    assert by_key["TEST-1"]["alreadyAttached"] is True
    assert by_key["TEST-1"]["verified"] is True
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


# ---------------------------------------------------------------------------
# Sidecar metrics: complete, partial, absent, malformed, and projection tests
# ---------------------------------------------------------------------------


def _write_packets_only_run(root: Path, keys: list[str]) -> None:
    """Set up a run with packets-only bugs (no session store needed)."""
    audit = root / "01-triage" / "audit"
    (audit / "metrics").mkdir(parents=True)
    packets = []
    for key in keys:
        packets.append(
            {
                "key": key,
                "verdict": "still_valid",
                "confidence": 0.85,
                "confidenceBasis": ["best evidence weight: 0.85"],
                "storyPoints": None,
                "storyPointsSuggestion": None,
                "validation": {"method": "runtime", "result": "reached"},
                "verification": {"affectedPathReached": True},
            }
        )
    (audit / "packets.json").write_text(
        json.dumps(
            {
                "schemaVersion": 3,
                "generatedAt": "2026-12-04T10:00:00Z",
                "packets": packets,
            }
        )
    )


# -- Complete sidecar: full timing, tokens, turns, skills, expectedButNotSeen --


def test_complete_sidecar_produces_full_schemaversion5_receipt(tmp_path):
    """A sidecar with all timing components produces the same fields as a
    session-backed receipt: wall/idle/model/tool/queue times, four token
    counters, turns, skill attribution with work/target counts and timing,
    and expectedButNotSeen — all validated and reconciled."""
    key = "SIDECAR-1"
    _write_packets_only_run(tmp_path, [key])
    sidecar = {
        "timing": {
            "wallMs": 50000,
            "idleMs": 10000,
            "modelMs": 25000,
            "toolMs": 12000,
            "toolQueueMs": 3000,
        },
        "turns": {"count": 8},
        "tokens": {
            "input": 12000,
            "output": 3000,
            "cacheRead": 40000,
            "cacheWrite": 1500,
        },
        "toolCalls": {"count": 15, "failed": 1},
        "skills": {
            "rhdh-bug-triage": {
                "role": "core skill of this investigation",
                "invocations": 0,
                "turns": 5,
                "calls": 10,
                "turnMs": 30000,
                "work": {
                    "code-search": {"turns": 3, "calls": 6, "turnMs": 18000},
                    "jira-read": {"turns": 2, "calls": 4, "turnMs": 12000},
                },
            },
            "rhdh-forge": {
                "role": "read-only GitHub and GitLab inspection",
                "attribution": "inferred",
                "invocations": 1,
                "turns": 3,
                "calls": 5,
                "turnMs": 20000,
                "targets": {
                    "redhat-developer/rhdh": {"calls": 3, "totalMs": 12000, "turnMs": 12000},
                    "redhat-developer/rhdh-plugins": {"calls": 2, "totalMs": 8000, "turnMs": 8000},
                },
            },
        },
        "expectedButNotSeen": {
            "rhdh-context": "resolves the released product version and its repositories",
        },
        "coverage": "complete",
        "model": "opus-4",
    }
    sidecar_path = tmp_path / "01-triage/audit/metrics" / f"{key}.chai.json"
    sidecar_path.write_text(json.dumps(sidecar))

    rollup = harvest_run(run_root=str(tmp_path), db_path=str(tmp_path / "none.db"))
    assert rollup["errors"] == []

    # Full receipt
    receipt = json.loads((tmp_path / "01-triage/audit/metrics" / f"{key}.json").read_text())
    assert receipt["recordSource"] == "packets-only"

    # Full timing breakdown preserved
    timing = receipt["timing"]
    assert timing["wallMs"] == 50000
    assert timing["idleMs"] == 10000
    assert timing["modelMs"] == 25000
    assert timing["toolMs"] == 12000
    assert timing["toolQueueMs"] == 3000
    assert timing["investigationMs"] == 50000
    # Reconciliation holds
    assert (
        timing["idleMs"] + timing["modelMs"] + timing["toolMs"] + timing["toolQueueMs"]
        == timing["wallMs"]
    )

    # Token counters: exactly the four valid keys
    assert receipt["tokens"] == {
        "input": 12000,
        "output": 3000,
        "cacheRead": 40000,
        "cacheWrite": 1500,
    }

    # Turns
    assert receipt["turns"] == {"count": 8}

    # Tool calls
    assert receipt["toolCalls"] == {"count": 15, "failed": 1}

    # Skills projected to schema shape
    assert "rhdh-bug-triage" in receipt["skills"]
    core = receipt["skills"]["rhdh-bug-triage"]
    assert core["turns"] == 5
    assert core["calls"] == 10
    assert core["turnMs"] == 30000
    assert "work" in core
    assert core["work"]["code-search"] == {"turns": 3, "calls": 6, "turnMs": 18000}

    forge = receipt["skills"]["rhdh-forge"]
    assert forge["turns"] == 3
    assert "targets" in forge
    assert forge["targets"]["redhat-developer/rhdh"]["calls"] == 3

    # expectedButNotSeen from sidecar
    assert "rhdh-context" in receipt["expectedButNotSeen"]

    # Safe enrichment
    assert receipt.get("coverage") == "complete"
    assert receipt.get("model") == "opus-4"

    # NO raw sidecar blob
    assert "chaiMetrics" not in receipt

    # Sanitized receipt also has full timing and no raw blob
    sanitized = json.loads(
        (tmp_path / "01-triage/audit/metrics" / f"{key}-triage-metrics.json").read_text()
    )
    assert sanitized["timing"]["wallMs"] == 50000
    assert sanitized["timing"]["idleMs"] == 10000
    assert sanitized["timing"]["modelMs"] == 25000
    assert sanitized["investigationMs"] == 50000
    assert sanitized["tokens"] == receipt["tokens"]
    assert sanitized["turns"] == receipt["turns"]
    assert "chaiMetrics" not in sanitized
    assert "sessions" not in sanitized
    # Skills sanitized with public targets only
    assert "rhdh-forge" in sanitized["skills"]


# -- Partial sidecar: wall time only --


def test_partial_sidecar_wall_only_leaves_decomposition_null(tmp_path):
    """A sidecar with only wallMs leaves idleMs/modelMs/toolMs/toolQueueMs as None."""
    key = "PARTIAL-1"
    _write_packets_only_run(tmp_path, [key])
    sidecar = {"wallMs": 42000}
    sidecar_path = tmp_path / "01-triage/audit/metrics" / f"{key}.chai.json"
    sidecar_path.write_text(json.dumps(sidecar))

    rollup = harvest_run(run_root=str(tmp_path), db_path=str(tmp_path / "none.db"))
    assert rollup["errors"] == []

    receipt = json.loads((tmp_path / "01-triage/audit/metrics" / f"{key}.json").read_text())
    timing = receipt["timing"]
    assert timing["wallMs"] == 42000
    assert timing["idleMs"] is None
    assert timing["modelMs"] is None
    assert timing["toolMs"] is None
    assert timing["toolQueueMs"] is None
    assert timing["investigationMs"] == 42000

    # Sanitized version also exposes the breakdown
    sanitized = json.loads(
        (tmp_path / "01-triage/audit/metrics" / f"{key}-triage-metrics.json").read_text()
    )
    assert sanitized["timing"]["wallMs"] == 42000
    assert sanitized["timing"]["idleMs"] is None


# -- No sidecar --


def test_no_sidecar_produces_null_timing_and_tokens(tmp_path):
    """Without a sidecar, timing is null, tokens/turns are from sessions (empty)."""
    key = "NOSIDECAR-1"
    _write_packets_only_run(tmp_path, [key])

    rollup = harvest_run(run_root=str(tmp_path), db_path=str(tmp_path / "none.db"))
    assert rollup["errors"] == []

    receipt = json.loads((tmp_path / "01-triage/audit/metrics" / f"{key}.json").read_text())
    assert receipt["timing"] is None
    assert receipt["tokens"] is None
    assert receipt["turns"] is None
    assert receipt["verdict"] == "still_valid"

    sanitized = json.loads(
        (tmp_path / "01-triage/audit/metrics" / f"{key}-triage-metrics.json").read_text()
    )
    assert sanitized["timing"] is None
    assert sanitized["investigationMs"] is None
    assert "chaiMetrics" not in sanitized
    # Nothing was measured: the attachment omits the zero-filled skills
    # block and expectedButNotSeen entirely instead of publishing defaults
    # that read like measurements. The full local receipt keeps them.
    assert "skills" not in sanitized
    assert "expectedButNotSeen" not in sanitized
    assert "skills" in receipt
    assert "expectedButNotSeen" in receipt
    assert rollup["unmeasured"] == [key]


# -- Malformed timing reconciliation --


def test_mismatched_timing_decomposition_raises_error(tmp_path):
    """When all four timing components are present but don't sum to wallMs,
    MetricsError is raised and the receipt is not written."""
    key = "MISMATCH-1"
    _write_packets_only_run(tmp_path, [key])
    sidecar = {
        "timing": {
            "wallMs": 50000,
            "idleMs": 10000,
            "modelMs": 25000,
            "toolMs": 12000,
            "toolQueueMs": 5000,  # 10000+25000+12000+5000 = 52000 != 50000
        },
    }
    sidecar_path = tmp_path / "01-triage/audit/metrics" / f"{key}.chai.json"
    sidecar_path.write_text(json.dumps(sidecar))

    rollup = harvest_run(run_root=str(tmp_path), db_path=str(tmp_path / "none.db"))
    assert len(rollup["errors"]) == 1
    assert "reconcile" in rollup["errors"][0]["error"]


# -- Token key validation --


def test_unknown_token_keys_are_dropped(tmp_path):
    """Only input/output/cacheRead/cacheWrite pass through; unknown keys are dropped."""
    key = "TOKENS-1"
    _write_packets_only_run(tmp_path, [key])
    sidecar = {
        "wallMs": 1000,
        "tokens": {
            "input": 500,
            "output": 100,
            "cacheRead": 2000,
            "cacheWrite": 50,
            "secretInternal": 999,
            "debugTrace": 42,
        },
    }
    sidecar_path = tmp_path / "01-triage/audit/metrics" / f"{key}.chai.json"
    sidecar_path.write_text(json.dumps(sidecar))

    harvest_run(run_root=str(tmp_path), db_path=str(tmp_path / "none.db"))

    receipt = json.loads((tmp_path / "01-triage/audit/metrics" / f"{key}.json").read_text())
    assert set(receipt["tokens"]) == {"input", "output", "cacheRead", "cacheWrite"}
    assert "secretInternal" not in json.dumps(receipt)

    sanitized = json.loads(
        (tmp_path / "01-triage/audit/metrics" / f"{key}-triage-metrics.json").read_text()
    )
    assert "secretInternal" not in json.dumps(sanitized)


# -- Cross-issue batch guard --


def test_unkeyed_shared_sidecar_does_not_apply_to_other_bugs(tmp_path):
    """An unkeyed chai.json blob must not cross-apply to a different bug in the
    same batch. Only keyed entries are accepted from shared files."""
    _write_packets_only_run(tmp_path, ["BATCH-1", "BATCH-2"])
    # Write a shared chai.json with an unkeyed blob (only wallMs, no key lookup)
    shared = tmp_path / "01-triage/audit/metrics/chai.json"
    shared.write_text(json.dumps({"wallMs": 99999, "tokens": {"input": 777}}))

    rollup = harvest_run(run_root=str(tmp_path), db_path=str(tmp_path / "none.db"))
    assert rollup["errors"] == []

    # Neither bug should have the shared timing since it's unkeyed
    for key in ("BATCH-1", "BATCH-2"):
        receipt = json.loads((tmp_path / f"01-triage/audit/metrics/{key}.json").read_text())
        assert receipt["timing"] is None

    # But a keyed shared file works
    shared.write_text(
        json.dumps(
            {
                "BATCH-1": {"wallMs": 11111},
                "BATCH-2": {"wallMs": 22222},
            }
        )
    )
    harvest_run(run_root=str(tmp_path), db_path=str(tmp_path / "none.db"))
    r1 = json.loads((tmp_path / "01-triage/audit/metrics/BATCH-1.json").read_text())
    r2 = json.loads((tmp_path / "01-triage/audit/metrics/BATCH-2.json").read_text())
    assert r1["timing"]["wallMs"] == 11111
    assert r2["timing"]["wallMs"] == 22222


# -- Skills projection: raw call arrays stripped --


def test_skills_projection_strips_raw_call_arrays(tmp_path):
    """Raw call arrays in sidecar skills are stripped; only aggregate counts
    survive in both the full and sanitized receipts."""
    key = "SKILLS-1"
    _write_packets_only_run(tmp_path, [key])
    sidecar = {
        "wallMs": 5000,
        "skills": {
            "rhdh-forge": {
                "role": "forge inspection",
                "turns": 2,
                "calls": 3,
                "turnMs": 4000,
                "targets": {
                    "redhat-developer/rhdh": {
                        "calls": 2,
                        "totalMs": 3000,
                        "turnMs": 3000,
                        # Raw call data that must be stripped
                        "callList": [
                            {"i": 1, "tool": "shell", "ms": 1500, "what": "gh api repos/..."}
                        ],
                    },
                },
            },
        },
    }
    sidecar_path = tmp_path / "01-triage/audit/metrics" / f"{key}.chai.json"
    sidecar_path.write_text(json.dumps(sidecar))

    harvest_run(run_root=str(tmp_path), db_path=str(tmp_path / "none.db"))

    receipt = json.loads((tmp_path / "01-triage/audit/metrics" / f"{key}.json").read_text())
    target = receipt["skills"]["rhdh-forge"]["targets"]["redhat-developer/rhdh"]
    # Aggregate counts present
    assert target["calls"] == 2
    assert target["totalMs"] == 3000
    # Raw call array stripped
    assert "callList" not in target
    assert "what" not in json.dumps(target)


# -- Safe projection: no unknown fields in sanitized output --


def test_sanitized_receipt_contains_no_unknown_fields(tmp_path):
    """The sanitized receipt is an explicit projection. Fields not in
    schemaVersion 5 are excluded, including any raw sidecar blob."""
    key = "SAFE-1"
    _write_packets_only_run(tmp_path, [key])
    sidecar = {
        "wallMs": 30000,
        "timing": {
            "wallMs": 30000,
            "idleMs": 5000,
            "modelMs": 15000,
            "toolMs": 8000,
            "toolQueueMs": 2000,
        },
        "tokens": {"input": 100, "output": 50, "cacheRead": 500, "cacheWrite": 10},
        "turns": 4,
        "toolCalls": {"count": 7},
        "skills": {"rhdh-bug-triage": {"turns": 4, "calls": 7, "turnMs": 25000}},
        "expectedButNotSeen": {"rhdh-context": "version resolution"},
        "coverage": "complete",
        "model": "opus-4",
        # Fields that must NOT appear in output
        "privateSessionId": "ses_abc123",
        "rawArguments": "--jql project=RHDHBUGS",
        "transcript": "Agent said: investigating...",
        "internalUrl": "https://internal.example.test/trace/abc",
    }
    sidecar_path = tmp_path / "01-triage/audit/metrics" / f"{key}.chai.json"
    sidecar_path.write_text(json.dumps(sidecar))

    harvest_run(run_root=str(tmp_path), db_path=str(tmp_path / "none.db"))

    sanitized = json.loads(
        (tmp_path / "01-triage/audit/metrics" / f"{key}-triage-metrics.json").read_text()
    )
    blob = json.dumps(sanitized)
    # None of these private fields should appear
    assert "privateSessionId" not in blob
    assert "ses_abc123" not in blob
    assert "rawArguments" not in blob
    assert "transcript" not in blob
    assert "internalUrl" not in blob
    assert "chaiMetrics" not in blob

    # Documented fields are present
    assert sanitized["schemaVersion"] == 5
    assert sanitized["issueKey"] == key
    assert sanitized["recordSource"] == "packets-only"
    assert sanitized["timing"]["wallMs"] == 30000
    assert sanitized["timing"]["idleMs"] == 5000
    assert sanitized["investigationMs"] == 30000
    assert sanitized["tokens"]["input"] == 100
    assert sanitized["turns"] == {"count": 4}


# -- Measured zero preserved --


def test_measured_zero_timing_preserved_not_treated_as_null(tmp_path):
    """A measured zero (e.g. idleMs=0) is preserved as 0, not coerced to None."""
    key = "ZERO-1"
    _write_packets_only_run(tmp_path, [key])
    sidecar = {
        "timing": {
            "wallMs": 20000,
            "idleMs": 0,
            "modelMs": 15000,
            "toolMs": 5000,
            "toolQueueMs": 0,
        },
    }
    sidecar_path = tmp_path / "01-triage/audit/metrics" / f"{key}.chai.json"
    sidecar_path.write_text(json.dumps(sidecar))

    harvest_run(run_root=str(tmp_path), db_path=str(tmp_path / "none.db"))

    receipt = json.loads((tmp_path / "01-triage/audit/metrics" / f"{key}.json").read_text())
    timing = receipt["timing"]
    assert timing["idleMs"] == 0
    assert timing["toolQueueMs"] == 0
    assert timing["idleMs"] is not None  # 0, not None


# -- CLI entry point: packets-only flag --


def test_cli_metrics_packets_only_with_complete_sidecar(tmp_path):
    """Exercise the full CLI path: `triage.py metrics --run ... --packets-only`
    with a complete sidecar produces the same sanitized schemaVersion 5 fields
    as a measured session-backed receipt."""
    from bugtriage.cli import main

    key = "CLI-1"
    _write_packets_only_run(tmp_path, [key])
    sidecar = {
        "timing": {
            "wallMs": 60000,
            "idleMs": 12000,
            "modelMs": 30000,
            "toolMs": 15000,
            "toolQueueMs": 3000,
        },
        "turns": 10,
        "tokens": {"input": 8000, "output": 2000, "cacheRead": 30000, "cacheWrite": 500},
        "toolCalls": {"count": 20, "failed": 0},
        "skills": {
            "rhdh-bug-triage": {
                "role": "core skill",
                "turns": 7,
                "calls": 14,
                "turnMs": 40000,
                "work": {
                    "code-search": {"turns": 4, "calls": 8, "turnMs": 24000},
                    "jira-read": {"turns": 3, "calls": 6, "turnMs": 16000},
                },
            },
            "rhdh-forge": {
                "role": "forge inspection",
                "turns": 3,
                "calls": 6,
                "turnMs": 20000,
                "targets": {
                    "redhat-developer/rhdh": {"calls": 6, "totalMs": 20000, "turnMs": 20000},
                },
            },
        },
        "expectedButNotSeen": {"rhdh-context": "version resolution"},
    }
    sidecar_path = tmp_path / "01-triage/audit/metrics" / f"{key}.chai.json"
    sidecar_path.write_text(json.dumps(sidecar))

    exit_code = main(["metrics", "--run", str(tmp_path), "--packets-only"])
    assert exit_code == 0

    sanitized_path = tmp_path / f"01-triage/audit/metrics/{key}-triage-metrics.json"
    sanitized = json.loads(sanitized_path.read_text())

    # Same fields as a session-backed receipt
    assert sanitized["schemaVersion"] == 5
    assert sanitized["recordSource"] == "packets-only"
    assert sanitized["timing"]["wallMs"] == 60000
    assert sanitized["timing"]["idleMs"] == 12000
    assert sanitized["timing"]["modelMs"] == 30000
    assert sanitized["timing"]["toolMs"] == 15000
    assert sanitized["timing"]["toolQueueMs"] == 3000
    assert sanitized["investigationMs"] == 60000
    assert sanitized["turns"] == {"count": 10}
    assert set(sanitized["tokens"]) == {"input", "output", "cacheRead", "cacheWrite"}
    assert "skills" in sanitized
    assert "rhdh-forge" in sanitized["skills"]
    assert sanitized["skills"]["rhdh-forge"]["turns"] == 3
    # expectedButNotSeen stays in the local full receipt, never the attachment
    assert "expectedButNotSeen" not in sanitized
    assert "chaiMetrics" not in sanitized
    assert "sessions" not in sanitized


# -- _project_chai_skills unit tests --


def test_project_chai_skills_handles_empty_and_none():
    assert _project_chai_skills(None) == {}
    assert _project_chai_skills({}) == {}
    assert _project_chai_skills({"skills": "not-a-dict"}) == {}


def test_project_chai_skills_strips_unknown_fields():
    chai = {
        "skills": {
            "test-skill": {
                "role": "test",
                "turns": 2,
                "calls": 4,
                "turnMs": 1000,
                "secretField": "should not appear",
                "rawCalls": [{"tool": "shell", "command": "ls"}],
            }
        }
    }
    result = _project_chai_skills(chai)
    assert "secretField" not in result["test-skill"]
    assert "rawCalls" not in result["test-skill"]
    assert result["test-skill"]["turns"] == 2


# -- _read_chai_metrics cross-issue guard --


def test_read_chai_metrics_per_key_accepts_direct_blob(tmp_path):
    """A per-key .chai.json file accepts a direct metrics blob."""
    root = tmp_path
    (root / "01-triage/audit/metrics").mkdir(parents=True)
    per_key = root / "01-triage/audit/metrics/TEST-1.chai.json"
    per_key.write_text(json.dumps({"wallMs": 5000}))
    result = _read_chai_metrics(root, "TEST-1")
    assert result == {"wallMs": 5000}


def test_read_chai_metrics_shared_rejects_unkeyed_blob(tmp_path):
    """A shared chai.json with an unkeyed blob returns None."""
    root = tmp_path
    (root / "01-triage/audit/metrics").mkdir(parents=True)
    shared = root / "01-triage/audit/metrics/chai.json"
    shared.write_text(json.dumps({"wallMs": 5000}))
    assert _read_chai_metrics(root, "TEST-1") is None


def test_read_chai_metrics_shared_accepts_keyed_entry(tmp_path):
    """A shared chai.json with a keyed entry returns that entry."""
    root = tmp_path
    (root / "01-triage/audit/metrics").mkdir(parents=True)
    shared = root / "01-triage/audit/metrics/chai.json"
    shared.write_text(json.dumps({"TEST-1": {"wallMs": 5000}}))
    result = _read_chai_metrics(root, "TEST-1")
    assert result == {"wallMs": 5000}
    # Other keys don't match
    assert _read_chai_metrics(root, "TEST-2") is None


# -- skill_revision: checkout walk-up and explicit override --


def test_skill_revision_walks_up_to_repository_root(tmp_path, monkeypatch):
    """.git lives at the repository root, five levels above the skill
    directory; the lookup must walk up to it, not stop at the skill
    directory."""
    import bugtriage.metrics as metrics

    sha = "a" * 40
    repo = tmp_path / "rhdh-skills"
    module_dir = repo / "skills/jira/rhdh-bug-triage/scripts/bugtriage"
    module_dir.mkdir(parents=True)
    (module_dir / "metrics.py").touch()
    git_dir = repo / ".git"
    (git_dir / "refs/heads").mkdir(parents=True)
    (git_dir / "HEAD").write_text("ref: refs/heads/main\n")
    (git_dir / "refs/heads/main").write_text(sha + "\n")
    monkeypatch.setattr(metrics, "__file__", str(module_dir / "metrics.py"))
    monkeypatch.delenv(metrics.REVISION_OVERRIDE_VAR, raising=False)
    assert metrics.skill_revision() == sha


def test_skill_revision_explicit_override(tmp_path, monkeypatch):
    """An installed copy with no .git resolves its revision from the
    override variable; a malformed override is an error, not a null."""
    import bugtriage.metrics as metrics

    module_dir = tmp_path / "installed/rhdh-bug-triage/scripts/bugtriage"
    module_dir.mkdir(parents=True)
    (module_dir / "metrics.py").touch()
    monkeypatch.setattr(metrics, "__file__", str(module_dir / "metrics.py"))
    monkeypatch.setenv(metrics.REVISION_OVERRIDE_VAR, "b" * 40)
    assert metrics.skill_revision() == "b" * 40
    monkeypatch.setenv(metrics.REVISION_OVERRIDE_VAR, "not-a-sha")
    with pytest.raises(MetricsError):
        metrics.skill_revision()


# -- record_attachment: host-delivered receipt bookkeeping --


def test_record_attachment_replaces_by_key_and_validates(tmp_path):
    """Host uploads are recorded as verified with the filename Jira
    reports; re-recording replaces the entry, and unknown receipts or
    malformed pairs are errors."""
    from bugtriage.metrics import record_attachment

    key = "REC-1"
    _write_packets_only_run(tmp_path, [key])
    harvest_run(run_root=str(tmp_path), db_path=str(tmp_path / "none.db"))

    recorded = record_attachment(str(tmp_path), [f"{key}=work_{key}-receipt-0.txt"])
    assert recorded[0]["key"] == key
    assert recorded[0]["file"] == f"{key}-triage-metrics.json"
    assert recorded[0]["remoteName"] == f"work_{key}-receipt-0.txt"
    assert recorded[0]["verified"] is True

    record_attachment(str(tmp_path), [f"{key}=renamed-again.txt"])
    document = json.loads((tmp_path / "01-triage/audit/delivery.json").read_text())
    attachments = document["attachments"]
    assert [item["remoteName"] for item in attachments] == ["renamed-again.txt"]
    assert document["schemaVersion"] == 1

    with pytest.raises(MetricsError):
        record_attachment(str(tmp_path), ["MIS-9=whatever.txt"])
    with pytest.raises(MetricsError):
        record_attachment(str(tmp_path), ["not-a-pair"])
