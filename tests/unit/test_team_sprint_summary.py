"""Sprint-number math and JQL building for /rhdh-team-sprint-summary.

The anchor (3301 = 2026-11-25, 3-week sprints) and the JQL shapes live in
`scripts/sprint_summary.py`. These tests pin both: if the anchor arithmetic
or a query clause drifts, a run quietly produces the wrong sprint or the
wrong issues, which is worse than a loud failure.
"""

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "skills"
    / "jira"
    / "rhdh-team-sprint-summary"
    / "scripts"
    / "sprint_summary.py"
)


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=True,
    )


def test_sprint_number_arithmetic():
    # Import through the file path so the script stays a standalone tool.
    sys.path.insert(0, str(SCRIPT.parent))
    try:
        import sprint_summary as s
    finally:
        sys.path.pop(0)

    assert s.sprint_number_for(dt.date(2026, 11, 25)) == 3301
    assert s.sprint_number_for(dt.date(2026, 12, 15)) == 3301
    assert s.sprint_number_for(dt.date(2026, 11, 24)) == 3300
    assert s.sprint_number_for(dt.date(2026, 12, 16)) == 3302
    assert s.sprint_window(3301) == (dt.date(2026, 11, 25), dt.date(2026, 12, 15))
    assert s.sprint_window(3302) == (dt.date(2026, 12, 16), dt.date(2027, 1, 5))

    assert s.sprint_name("COPE", 3301) == "RHDH COPE 3301"
    assert s.normalize_team("RHDH COPE") == "COPE"
    assert s.normalize_team("  RHDH   COPE ") == "COPE"
    assert s.normalize_team("rhdh cope") == "cope"
    assert s.parse_sprint("3301", "RHDH COPE") == (3301, "RHDH COPE 3301")
    assert s.parse_sprint("rhdh cope 3301", None) == (3301, "RHDH COPE 3301")
    assert s.parse_sprint(None, "COPE") == (
        s.sprint_number_for(dt.date.today()),
        "RHDH COPE " + str(s.sprint_number_for(dt.date.today())),
    )


def test_jql_clauses():
    jql = run("--team", "RHDH COPE", "--sprint", "3301", "--json").stdout
    data = json.loads(jql)
    assert data["sprint"] == "RHDH COPE 3301"
    assert data["next_sprint"] == "RHDH COPE 3302"
    assert "assignee = currentUser()" in data["jql"]
    assert 'sprint = "RHDH COPE 3301"' in data["jql"]
    assert "resolution is not empty" in data["jql"]
    assert "updated >=" not in data["jql"]  # default: completed only
    assert "resolution is empty" in data["jql_next"]
    assert 'sprint = "RHDH COPE 3302"' in data["jql_next"]

    wip = json.loads(
        run("--team", "RHDH COPE", "--sprint", "3301", "--include-wip", "--json").stdout
    )
    assert "resolution is not empty or updated >= -21d" in wip["jql"]

    email = json.loads(
        run("--sprint", "RHDH COPE 3301", "--assignee", "x@redhat.com", "--json").stdout
    )
    assert 'assignee = "x@redhat.com"' in email["jql"]
    assert email["defaulted"] is False

    team = json.loads(run("--team", "cope", "--team-id", "uuid-1", "--json").stdout)
    assert '"Team[Team]" = "uuid-1"' in team["jql"]
    assert team["defaulted"] is True


def test_team_required_without_full_sprint_name():
    missing = subprocess.run(
        [sys.executable, str(SCRIPT), "--sprint", "3301"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing.returncode != 0
    assert "team required" in missing.stderr
