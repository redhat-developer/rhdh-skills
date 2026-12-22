"""Offline behavior tests for the failure-triage path of the RC verification script.

The fixtures are trimmed copies of real artifacts from the public results
bucket: a Playwright namespace report, the ci-operator step graph, Prow's own
job JUnit, and the `reporting/STATUS_*` files an RHDH job writes. Nothing here
reaches the network: the module's HTTP and subprocess entry points fail the test
if they are called, and every artifact comes from a path-keyed fake.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = PROJECT_ROOT / "skills" / "release" / "rhdh-rc-verify" / "scripts" / "rc_verify.py"
SPEC = importlib.util.spec_from_file_location("rc_verify", SCRIPT)
assert SPEC and SPEC.loader
RC = importlib.util.module_from_spec(SPEC)
sys.modules["rc_verify"] = RC
SPEC.loader.exec_module(RC)

ANNOUNCEMENT = {"version": "2.1.1", "branch": "release-2.1"}
JOB = "periodic-ci-redhat-developer-rhdh-release-2.1-e2e-ocp-helm-nightly"
TEST = "e2e-ocp-helm-nightly"
STEP = f"artifacts/{TEST}/redhat-developer-rhdh-ocp-helm-nightly"

# A showcase namespace report: one failing testcase, one pass, one retried pass.
SHOWCASE_JUNIT = """\
<testsuites id="" name="" tests="3" failures="1" skipped="0" errors="0" time="20.5">
<testsuite name="catalog-timestamp.spec.ts" timestamp="2026-12-17T02:40:37.938Z" \
hostname="showcase" tests="1" failures="1" skipped="0" time="5.1" errors="0">
<testcase name="Test timestamp column on Catalog &#8250; Toggle CREATED AT to sort" \
classname="catalog-timestamp.spec.ts" time="5.1">
<properties>
<property name="component" value="core">
</property>
</properties>
<failure message="expect(locator).not.toBeEmpty() failed" type="FAILURE">
<![CDATA[  [showcase] &#8250; catalog-timestamp.spec.ts:14:7 &#8250; Test timestamp column on Catalog
    Error: expect(locator).not.toBeEmpty() failed
]]>
</failure>
</testcase>
</testsuite>
<testsuite name="smoke-test.spec.ts" timestamp="2026-12-17T02:40:37.938Z" \
hostname="smoke-test" tests="1" failures="0" skipped="0" time="3.4" errors="0">
<testcase name="Smoke test &#8250; Verify the RHDH instance homepage renders" \
classname="smoke-test.spec.ts" time="3.4">
</testcase>
</testsuite>
<testsuite name="audit-log/auditor-rbac.spec.ts" hostname="showcase-rbac" \
tests="1" failures="0" skipped="0" time="12.0" errors="0">
<testcase name="Auditor check for RBAC Plugin &#8250; role-read" \
classname="audit-log/auditor-rbac.spec.ts" time="12.0">
<system-out>
<![CDATA[Login successful.
Retry #1 &#8250;&#8250;&#8250;
[[ATTACHMENT|test-results/auditor-rbac-role-read-showcase-rbac-retry1/trace.zip]]
]]>
</system-out>
</testcase>
</testsuite>
</testsuites>
"""

# The same shape as the overlay job: no `reporting/`, one Playwright report.
OVERLAY_JUNIT = """\
<testsuites id="" name="" tests="2" failures="1" skipped="0" errors="1" time="40">
<testsuite name="../workspaces/extensions/e2e-tests/tests/specs/extensions.spec.ts" \
hostname="extensions" tests="2" failures="1" skipped="0" time="40" errors="1">
<testcase name="Admin &gt; Extensions &#8250; Verify plugin configuration is visible" \
classname="../workspaces/extensions/e2e-tests/tests/specs/extensions.spec.ts" time="20">
<error message="expect(received).toContain(expected) // indexOf" type="Error">
<![CDATA[  [extensions] &#8250; extensions.spec.ts:22:5 &#8250; Admin > Extensions
]]>
</error>
</testcase>
<testcase name="Admin &gt; Extensions &#8250; Verify a package installs" \
classname="../workspaces/extensions/e2e-tests/tests/specs/extensions.spec.ts" time="20">
<flakyFailure message="locator.waitFor: Timeout 20000ms exceeded." type="FAILURE" time="10">
<stackTrace>TimeoutError</stackTrace>
</flakyFailure>
</testcase>
</testsuite>
</testsuites>
"""

JUNIT_OPERATOR = """\
<testsuites>
<testsuite name="step graph" tests="4" skipped="0" failures="2" time="690">
<testcase name="" time="0.0001"><properties></properties></testcase>
<testcase name="Find the input image ci-mapt-v0.14.3 and tag it into the pipeline" time="1.2" />
<testcase name="Run multi-stage step redhat-developer-rhdh-eks-mapt-create" time="675">
<failure message="">error: update failed</failure>
</testcase>
<testcase name="Run multi-stage step redhat-developer-rhdh-eks-mapt-destroy" time="10" />
<testcase name="Run multi-stage step redhat-developer-rhdh-send-alert" time="1">
<failure message="">wrapped process failed</failure>
</testcase>
</testsuite>
</testsuites>
"""

PROWJOB_TIMEOUT = """\
<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="prowjob-junit" tests="1" skipped="0" failures="1" time="8257">
  <testcase name="Job run should complete before timeout" time="8257">
    <failure>{"component":"entrypoint","msg":"Process did not finish before 2h0m0s timeout"}</failure>
  </testcase>
</testsuite>
"""

PROWJOB_OK = """\
<testsuite name="prowjob-junit" tests="1" skipped="0" failures="0" time="5077">
  <testcase name="Job run should complete before timeout" time="5077">
  </testcase>
</testsuite>
"""

REPORTING_DEPLOYED = {
    f"{STEP}/artifacts/reporting/STATUS_DEPLOYMENT_NAMESPACE.txt": "showcase\nshowcase-rbac\n",
    f"{STEP}/artifacts/reporting/STATUS_FAILED_TO_DEPLOY.txt": "false\nfalse\n",
    f"{STEP}/artifacts/reporting/STATUS_NUMBER_OF_TEST_FAILED.txt": "1\n0\n",
}

REPORTING_NOT_DEPLOYED = {
    f"{STEP}/artifacts/reporting/STATUS_DEPLOYMENT_NAMESPACE.txt": "showcase\nshowcase-rbac\n",
    f"{STEP}/artifacts/reporting/STATUS_FAILED_TO_DEPLOY.txt": "true\nfalse\n",
    f"{STEP}/artifacts/reporting/STATUS_NUMBER_OF_TEST_FAILED.txt": "N/A\n0\n",
}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """No test may reach the network or run a native CLI."""

    def unexpected_io(*_args, **_kwargs):
        pytest.fail("Unexpected network or subprocess access")

    monkeypatch.setattr(RC.OPENER, "open", unexpected_io)
    monkeypatch.setattr(RC.subprocess, "run", unexpected_io)


class FakeArtifacts:
    """One run's artifacts as a path -> text map, with listings derived from it."""

    def __init__(self, files=None, *, unreadable=False):
        self.files = dict(files or {})
        self.unreadable = unreadable

    def _guard(self, what):
        if self.unreadable:
            raise RC.RcVerifyError(f"{what} could not be read")

    def listing(self, path=""):
        self._guard("the artifact listing")
        prefix = f"{path.strip('/')}/" if path.strip("/") else ""
        directories, files = set(), set()
        for name in self.files:
            if not name.startswith(prefix):
                continue
            rest = name[len(prefix) :]
            if "/" in rest:
                directories.add(f"{prefix}{rest.split('/', 1)[0]}/")
            else:
                files.add(name)
        return sorted(directories), sorted(files)

    def text(self, path):
        self._guard("the artifact")
        return self.files.get(path.strip("/"))


class FakeProw:
    """A Prow history stand-in."""

    def __init__(self, history=None):
        self.history = history or []

    def job_history(self, job):  # noqa: ARG002 - signature is the contract
        return list(self.history)


def artifacts_for(runs):
    """Build the factory triage takes from a run id -> artifact map."""

    def build(job, run_id):  # noqa: ARG001 - signature is the contract
        value = runs[run_id]
        return value if isinstance(value, FakeArtifacts) else FakeArtifacts(value)

    return build


def run(run_id="1", started="2026-12-17T02:30:00Z", result="FAILURE", verdict="rc"):
    return {
        "id": run_id,
        "started": started,
        "duration": 3_600_000_000_000,
        "result": result,
        "url": f"https://prow.example/{run_id}",
        "short": TEST,
        "verdict": verdict,
    }


def scan_entry(runs, name=TEST, repo_key="rhdh"):
    return {
        "repo": RC.REPOS[repo_key],
        "repo_key": repo_key,
        "name": name,
        "runs": runs,
        "best_run": runs[-1] if runs else None,
        "verdict": "rc",
        "running": None,
    }


def history(*runs):
    return [
        {
            "id": item["id"],
            "started": item["started"],
            "result": item["result"],
            "url": item["url"],
        }
        for item in runs
    ]


def triage(scan, runs, *, plan=None, prow_history=None, limit=10):
    return RC.triage(
        ANNOUNCEMENT,
        {"jobs": scan},
        plan_report=plan,
        history=limit,
        prow=FakeProw(
            prow_history
            if prow_history is not None
            else history(*(scan[0]["runs"] if scan else []))
        ),
        make_artifacts=artifacts_for(runs),
    )


CANDIDATE_STEP_FAILED = """\
<testsuites>
<testsuite name="step graph" tests="1" skipped="0" failures="1" time="100">
<testcase name="Run multi-stage step redhat-developer-rhdh-ocp-helm-nightly" time="100">
<failure message="">step failed</failure>
</testcase>
</testsuite>
</testsuites>
"""


def helm_run_files(junit=SHOWCASE_JUNIT, reporting=REPORTING_DEPLOYED, steps=JUNIT_OPERATOR):
    """The artifacts a Helm job writes when its RHDH step ran and its tests ran."""
    files = {
        f"{STEP}/artifacts/showcase/junit-results.xml": junit,
        f"{STEP}/build-log.txt": "Using image: quay.io/rhdh/rhdh-hub-rhel10:2.1\n",
        "artifacts/junit_operator.xml": steps,
        "prowjob_junit.xml": PROWJOB_OK,
    }
    files.update(reporting)
    return files


# --- JUnit ---


def test_junit_failure_keeps_title_file_project_and_message():
    parsed = RC.parse_junit(SHOWCASE_JUNIT)

    failure = parsed["failed"][0]
    assert failure["title"] == "Test timestamp column on Catalog \u203a Toggle CREATED AT to sort"
    assert failure["file"] == "catalog-timestamp.spec.ts"
    assert failure["project"] == "showcase"
    assert failure["message"] == "expect(locator).not.toBeEmpty() failed"


def test_junit_retried_pass_is_flaky_not_failed():
    parsed = RC.parse_junit(SHOWCASE_JUNIT)

    assert [test["title"] for test in parsed["flaky"]] == [
        "Auditor check for RBAC Plugin \u203a role-read"
    ]
    assert parsed["failed"][0]["title"].startswith("Test timestamp column")
    assert RC.test_identity(parsed["flaky"][0]) not in {
        RC.test_identity(test) for test in parsed["failed"]
    }


def test_junit_flaky_marker_from_playwright_1_60_is_not_a_failure():
    parsed = RC.parse_junit(OVERLAY_JUNIT, "extensions")

    assert [test["title"] for test in parsed["flaky"]] == [
        "Admin > Extensions \u203a Verify a package installs"
    ]
    assert [test["title"] for test in parsed["failed"]] == [
        "Admin > Extensions \u203a Verify plugin configuration is visible"
    ]


def test_failure_message_ignores_a_location_attribute():
    element = RC.junit_document(
        '<testcase name="t" classname="f.spec.ts"><error message="f.spec.ts:12:3 title">'
        "  [showcase] \u203a f.spec.ts:12:3 \u203a title\n\n    AggregateError: rds slot 1 failed\n"
        "</error></testcase>"
    )

    assert RC.failure_message(element.find("error")) == "AggregateError: rds slot 1 failed"


def test_unreadable_junit_is_an_error_not_a_crash():
    with pytest.raises(RC.RcVerifyError):
        RC.parse_junit("<testsuites><testsuite>", "showcase")


# --- Stage ---


def stage(files):
    artifacts = FakeArtifacts(files)
    analysis = RC.analyze_run(JOB, run(), artifacts, "rhdh")
    return analysis["stage"], analysis["stage_reason"], analysis


def test_stage_is_infra_when_the_cluster_step_failed_before_the_rhdh_step():
    files = {
        "artifacts/junit_operator.xml": JUNIT_OPERATOR,
        "prowjob_junit.xml": PROWJOB_OK,
    }

    stage_name, reason, analysis = stage(files)

    assert stage_name == "infra"
    assert "eks-mapt-create" in reason
    assert analysis["failed_steps"] == [
        "redhat-developer-rhdh-eks-mapt-create",
        "redhat-developer-rhdh-send-alert",
    ]


def test_stage_is_test_when_a_junit_testcase_failed():
    stage_name, _, analysis = stage(helm_run_files())

    assert stage_name == "test"
    assert analysis["failed_tests"][0]["file"] == "catalog-timestamp.spec.ts"


def test_stage_is_deploy_when_a_namespace_never_deployed():
    files = helm_run_files(junit=PROWJOB_OK, reporting=REPORTING_NOT_DEPLOYED)
    del files[f"{STEP}/artifacts/showcase/junit-results.xml"]

    stage_name, reason, analysis = stage(files)

    assert stage_name == "deploy"
    assert "did not become ready" in reason
    assert analysis["deploy_namespaces"] == ["showcase"]


def test_stage_is_timeout_when_only_the_entrypoint_timeout_failed():
    files = helm_run_files(junit=PROWJOB_OK)
    del files[f"{STEP}/artifacts/showcase/junit-results.xml"]
    files["prowjob_junit.xml"] = PROWJOB_TIMEOUT

    stage_name, _, analysis = stage(files)

    assert stage_name == "timeout"
    assert analysis["timed_out"] is True


def test_stage_is_infra_when_the_log_never_shows_rhdh_deployed():
    files = helm_run_files(junit=PROWJOB_OK, reporting={}, steps=CANDIDATE_STEP_FAILED)
    del files[f"{STEP}/artifacts/showcase/junit-results.xml"]
    files[f"{STEP}/build-log.txt"] = 'Using project "default".\n'

    stage_name, reason, _ = stage(files)

    assert stage_name == "infra"
    assert "never showed RHDH being deployed" in reason


def test_stage_is_unknown_when_the_run_wrote_nothing_readable():
    stage_name, reason, _ = stage({})

    assert stage_name == "unknown"
    assert reason


# --- Streak, recurrence, RC onset ---


def test_streak_counts_backwards_from_the_failed_run():
    played = [
        run("5", "2026-12-18T02:30:00Z", "SUCCESS"),
        run("4", "2026-12-17T02:30:00Z", "FAILURE"),
        run("3", "2026-12-16T02:30:00Z", "FAILURE"),
        run("2", "2026-12-15T02:30:00Z", "SUCCESS"),
    ]

    streak = RC.history_streak(played, 10, anchor=played[1])

    assert streak["consecutive_failures"] == 2
    assert streak["failing_since"] == "2026-12-16T02:30:00Z"
    assert streak["failing_run_id"] == "3"
    assert streak["last_success"]["id"] == "2"
    assert streak["failures_in_history"] == "2/3"


def test_streak_reports_no_success_when_the_window_ends_in_failures():
    played = [run("3", "2026-12-16T02:30:00Z"), run("2", "2026-12-15T02:30:00Z")]

    streak = RC.history_streak(played, 10, anchor=played[0])

    assert streak["consecutive_failures"] == 2
    assert streak["last_success"] is None
    assert streak["failures_in_history"] == "2/2"


def test_rc_onset_is_with_rc_when_the_streak_starts_at_the_first_rc_run():
    window = [
        run("2", "2026-12-17T02:30:00Z", "FAILURE", "rc"),
        run("1", "2026-12-16T02:30:00Z", "SUCCESS", "older"),
    ]
    streak = RC.history_streak(window, 10, anchor=window[0])

    state, _ = RC.rc_onset(window, streak)

    assert state == "with-rc"


def test_rc_onset_is_before_rc_when_the_failures_predate_the_rc():
    window = [
        run("3", "2026-12-17T02:30:00Z", "FAILURE", "rc"),
        run("2", "2026-12-16T02:30:00Z", "FAILURE", "older"),
        run("1", "2026-12-15T02:30:00Z", "SUCCESS", "older"),
    ]
    streak = RC.history_streak(window, 10, anchor=window[0])

    state, _ = RC.rc_onset(window, streak)

    assert state == "before-rc"


def test_rc_onset_is_after_rc_when_the_rc_passed_and_the_job_broke_later():
    window = [
        run("4", "2026-12-19T02:30:00Z", "FAILURE", "rc"),
        run("3", "2026-12-18T02:30:00Z", "FAILURE", "rc"),
        run("2", "2026-12-17T02:30:00Z", "SUCCESS", "rc"),
        run("1", "2026-12-16T02:30:00Z", "SUCCESS", "older"),
    ]
    streak = RC.history_streak(window, 10, anchor=window[0])

    state, reason = RC.rc_onset(window, streak)

    assert state == "after-rc"
    assert "after the RC" in reason


def test_rc_onset_ignores_a_newer_build():
    window = [run("2", "2026-12-17T02:30:00Z", "FAILURE", "newer")]

    state, reason = RC.rc_onset(window, RC.history_streak(window, 10, anchor=window[0]))

    assert state == "unknown"
    assert "RC" in reason


def test_rc_onset_is_unknown_without_an_rc_run():
    window = [run("1", "2026-12-16T02:30:00Z", "FAILURE", "older")]
    streak = RC.history_streak(window, 10, anchor=window[0])

    state, reason = RC.rc_onset(window, streak)

    assert state == "unknown"
    assert reason


def test_recurring_test_counts_the_earlier_failed_runs():
    previous = helm_run_files()
    scan = [
        scan_entry(
            [
                run("2", "2026-12-17T02:30:00Z"),
                run("1", "2026-12-16T02:30:00Z"),
            ]
        )
    ]
    runs = {"2": previous, "1": previous}

    report = triage(
        scan,
        runs,
        prow_history=[
            {"id": "2", "started": "2026-12-17T02:30:00Z", "result": "FAILURE", "url": "u2"},
            {"id": "1", "started": "2026-12-16T02:30:00Z", "result": "FAILURE", "url": "u1"},
        ],
    )

    test = report["rows"][0]["failed_tests"][0]
    assert test["runs"] == 2
    assert test["recurring"] is True
    assert test["new"] is False
    assert report["rows"][0]["streak"]["consecutive_failures"] == 2


# --- Hint ---


def test_hint_is_retrigger_for_an_infra_stage():
    scan = [scan_entry([run("1", "2026-12-17T02:30:00Z")])]
    files = {"artifacts/junit_operator.xml": JUNIT_OPERATOR, "prowjob_junit.xml": PROWJOB_OK}

    report = triage(scan, {"1": files})

    assert report["rows"][0]["hint"] == "retrigger"
    assert "infra" in report["rows"][0]["reason"]


def test_hint_is_acknowledge_when_the_same_failure_predates_the_rc():
    files = helm_run_files()
    scan = [
        scan_entry(
            [
                run("3", "2026-12-18T02:30:00Z", "FAILURE", "rc"),
                run("2", "2026-12-17T02:30:00Z", "FAILURE", "older"),
                run("1", "2026-12-16T02:30:00Z", "SUCCESS", "older"),
            ]
        )
    ]

    report = triage(
        scan,
        {"3": files, "2": files},
        prow_history=[
            {"id": "3", "started": "2026-12-18T02:30:00Z", "result": "FAILURE", "url": "u3"},
            {"id": "2", "started": "2026-12-17T02:30:00Z", "result": "FAILURE", "url": "u2"},
            {"id": "1", "started": "2026-12-16T02:30:00Z", "result": "SUCCESS", "url": "u1"},
        ],
    )

    row = report["rows"][0]
    assert row["started_with_rc"] is False
    assert row["hint"] == "acknowledge-candidate"


def test_hint_is_possible_blocker_when_the_failure_started_with_the_rc():
    files = helm_run_files()
    scan = [
        scan_entry(
            [
                run("3", "2026-12-18T02:30:00Z", "FAILURE", "rc"),
                run("2", "2026-12-17T02:30:00Z", "FAILURE", "rc"),
                run("1", "2026-12-16T02:30:00Z", "SUCCESS", "older"),
            ]
        )
    ]

    report = triage(
        scan,
        {"3": files, "2": files},
        prow_history=[
            {"id": "3", "started": "2026-12-18T02:30:00Z", "result": "FAILURE", "url": "u3"},
            {"id": "2", "started": "2026-12-17T02:30:00Z", "result": "FAILURE", "url": "u2"},
            {"id": "1", "started": "2026-12-16T02:30:00Z", "result": "SUCCESS", "url": "u1"},
        ],
    )

    row = report["rows"][0]
    assert row["started_with_rc"] is True
    assert row["hint"] == "possible-blocker"


def test_hint_is_unclear_when_the_failure_began_after_the_rc():
    files = helm_run_files()
    scan = [
        scan_entry(
            [
                run("4", "2026-12-19T02:30:00Z", "FAILURE", "rc"),
                run("3", "2026-12-18T02:30:00Z", "FAILURE", "rc"),
                run("2", "2026-12-17T02:30:00Z", "SUCCESS", "rc"),
                run("1", "2026-12-16T02:30:00Z", "SUCCESS", "older"),
            ]
        )
    ]

    report = triage(
        scan,
        {"4": files, "3": files},
        prow_history=[
            {"id": "4", "started": "2026-12-19T02:30:00Z", "result": "FAILURE", "url": "u4"},
            {"id": "3", "started": "2026-12-18T02:30:00Z", "result": "FAILURE", "url": "u3"},
            {"id": "2", "started": "2026-12-17T02:30:00Z", "result": "SUCCESS", "url": "u2"},
            {"id": "1", "started": "2026-12-16T02:30:00Z", "result": "SUCCESS", "url": "u1"},
        ],
    )

    row = report["rows"][0]
    assert row["started_with_rc"] is None
    assert row["rc_onset"] == "after-rc"
    assert row["hint"] == "unclear"
    assert "after the RC" in row["reason"]


def test_hint_names_the_after_rc_onset_for_a_single_post_rc_failure():
    other_suite = {
        f"{STEP}/artifacts/showcase/junit-results.xml": (
            '<testsuites><testsuite name="other.spec.ts" hostname="showcase">'
            '<testcase name="Other \u203a passes" classname="other.spec.ts" time="1"/>'
            "</testsuite></testsuites>"
        ),
        f"{STEP}/build-log.txt": "Using image: x\n",
        "artifacts/junit_operator.xml": JUNIT_OPERATOR,
        "prowjob_junit.xml": PROWJOB_OK,
    }
    other_suite.update(REPORTING_DEPLOYED)
    scan = [
        scan_entry(
            [
                run("3", "2026-12-18T02:30:00Z", "FAILURE", "rc"),
                run("2", "2026-12-17T02:30:00Z", "SUCCESS", "rc"),
                run("1", "2026-12-16T02:30:00Z", "SUCCESS", "older"),
            ]
        )
    ]

    report = triage(
        scan,
        {"3": helm_run_files(), "2": other_suite},
        prow_history=[
            {"id": "3", "started": "2026-12-18T02:30:00Z", "result": "FAILURE", "url": "u3"},
            {"id": "2", "started": "2026-12-17T02:30:00Z", "result": "SUCCESS", "url": "u2"},
            {"id": "1", "started": "2026-12-16T02:30:00Z", "result": "SUCCESS", "url": "u1"},
        ],
    )

    row = report["rows"][0]
    assert row["rc_onset"] == "after-rc"
    assert row["hint"] == "unclear"
    assert "after the RC" in row["reason"]


def test_hint_is_retrigger_when_the_same_test_passed_in_the_previous_run():
    passing = {
        f"{STEP}/artifacts/showcase/junit-results.xml": (
            '<testsuites><testsuite name="catalog-timestamp.spec.ts" hostname="showcase">'
            '<testcase name="Test timestamp column on Catalog \u203a Toggle CREATED AT to sort" '
            'classname="catalog-timestamp.spec.ts" time="1"/></testsuite></testsuites>'
        ),
        f"{STEP}/build-log.txt": "Using image: x\n",
        "artifacts/junit_operator.xml": JUNIT_OPERATOR,
        "prowjob_junit.xml": PROWJOB_OK,
    }
    passing.update(REPORTING_DEPLOYED)
    scan = [
        scan_entry(
            [
                run("2", "2026-12-17T02:30:00Z", "FAILURE", "rc"),
                run("1", "2026-12-16T02:30:00Z", "SUCCESS", "older"),
            ]
        )
    ]

    report = triage(
        scan,
        {"2": helm_run_files(), "1": passing},
        prow_history=[
            {"id": "2", "started": "2026-12-17T02:30:00Z", "result": "FAILURE", "url": "u2"},
            {"id": "1", "started": "2026-12-16T02:30:00Z", "result": "SUCCESS", "url": "u1"},
        ],
    )

    assert report["rows"][0]["hint"] == "retrigger"
    assert "previous run" in report["rows"][0]["reason"]


# --- Jira search ---


def test_jira_terms_name_the_job_platform_and_failing_tests():
    search = RC.jira_search(
        "periodic-ci-redhat-developer-rhdh-release-2.1-e2e-eks-operator-nightly",
        "e2e-eks-operator-nightly",
        "rhdh",
        [{"title": "Login flow \u203a Keycloak login timeout", "project": "showcase-runtime"}],
    )

    assert search["terms"][0] == (
        "periodic-ci-redhat-developer-rhdh-release-2.1-e2e-eks-operator-nightly"
    )
    assert "e2e-eks-operator-nightly" in search["terms"]
    assert "EKS operator nightly" in search["terms"]
    assert "EKS nightly" not in search["terms"]
    assert "showcase-runtime" in search["terms"]
    assert "Keycloak login timeout" in search["terms"]
    assert "Login flow" in search["terms"]
    assert search["jql"].startswith("project = RHDHBUGS AND labels = ci-fail")
    assert 'text ~ "\\"EKS operator nightly\\""' in search["jql"]
    assert search["jql"].endswith("ORDER BY updated DESC")


def test_jira_terms_for_an_overlay_job_skip_the_shared_test_name():
    job = "periodic-ci-redhat-developer-rhdh-plugin-export-overlays-release-2.1-e2e-ocp-operator-nightly"
    tests = [
        {
            "title": f"Scorecard Filecheck Tests \u203a check {index}",
            "file": "../workspaces/scorecard/e2e-tests/tests/specs/scorecard-filecheck.spec.ts",
            "project": "scorecard-filecheck",
        }
        for index in range(RC.JQL_MAX_TESTS)
    ]

    search = RC.jira_search(job, "e2e-ocp-operator-nightly", "overlays", tests)

    assert search["terms"][0] == job
    assert "e2e-ocp-operator-nightly" not in search["terms"]
    assert "plugin export overlays" not in search["terms"]
    assert "Scorecard Filecheck Tests" in search["terms"]
    assert f"check {RC.JQL_MAX_TESTS - 1}" in search["terms"]


def test_jira_describe_block_drops_a_trailing_slot_number():
    search = RC.jira_search(
        "job",
        "e2e-ocp-operator-nightly",
        "rhdh",
        [
            {
                "title": "RDS PostgreSQL slot 1 \u203a retains catalog data",
                "project": "showcase-runtime",
            }
        ],
    )

    assert "RDS PostgreSQL slot" in search["terms"]


def test_jira_describe_block_keeps_a_version_number():
    search = RC.jira_search(
        "job",
        "e2e-ocp-operator-nightly",
        "rhdh",
        [{"title": "PostgreSQL 15 \u203a retains catalog data", "project": "showcase-runtime"}],
    )

    assert "PostgreSQL 15" in search["terms"]
    assert "PostgreSQL" not in search["terms"]


def test_jira_terms_are_escaped_and_bounded():
    tests = [{"title": f'test {index} \u203a a "quoted" title'} for index in range(10)]

    search = RC.jira_search("job", "e2e-gke-helm-nightly", "rhdh", tests)

    assert len(search["terms"]) <= RC.JQL_MAX_TERMS
    assert '\\"' in search["jql"]
    assert search["jql"].count("text ~") == len(search["terms"])


def test_jql_term_caps_the_raw_term_before_escaping():
    at_cap = "a" * (RC.JQL_MAX_TERM_CHARS - 1) + '"'

    escaped = RC.jql_term(at_cap)
    over_cap = RC.jql_term("b" * (RC.JQL_MAX_TERM_CHARS + 10) + '"')

    assert escaped.endswith('\\"')
    assert escaped.count("\\") == 1
    assert len(over_cap) == RC.JQL_MAX_TERM_CHARS
    assert not over_cap.endswith("\\")


def test_jira_search_without_terms_still_emits_a_valid_jql():
    search = RC.jira_search("job", "", "rhdh", [])

    assert search["terms"] == []
    assert "text ~" not in search["jql"]
    assert search["jql"].endswith(
        "(statusCategory != Done OR resolved >= -30d) ORDER BY updated DESC"
    )


# --- Plan relevance and assembly ---


def test_relevant_flag_is_copied_from_the_plan_and_null_without_it():
    scan = [scan_entry([run("1", "2026-12-17T02:30:00Z")])]
    plan = {"jobs": [{"repo": RC.RHDH_REPO, "name": TEST, "relevant": True, "group": None}]}

    without = triage(scan, {"1": helm_run_files()})
    with_plan = triage(scan, {"1": helm_run_files()}, plan=plan)

    assert without["rows"][0]["relevant"] is None
    assert with_plan["rows"][0]["relevant"] is True


def test_relevant_flag_comes_from_a_real_plan_for_a_group_member_and_a_bystander():
    aks = scan_entry([run("1", "2026-12-17T02:30:00Z")], name="e2e-aks-helm-nightly")
    gke = scan_entry([run("1", "2026-12-17T02:30:00Z")], name="e2e-gke-helm-nightly")
    announcement = {
        "version": "2.1.1",
        "kind": "z-stream",
        "branch": "release-2.1",
        "components": {},
        "chart": None,
    }
    plan = RC.plan(
        announcement,
        {
            "configured": {
                "rhdh": [
                    "e2e-ocp-helm-nightly",
                    "e2e-ocp-operator-nightly",
                    "e2e-ocp-helm-upgrade-nightly",
                    "e2e-aks-helm-nightly",
                    "e2e-eks-helm-nightly",
                    "e2e-eks-operator-nightly",
                    "e2e-gke-helm-nightly",
                ],
                "overlays": [],
            },
            "jobs": [aks, gke],
        },
    )

    report = triage([aks, gke], {"1": helm_run_files()}, plan=plan)

    assert {row["name"]: row["relevant"] for row in report["rows"]} == {
        "e2e-aks-helm-nightly": True,
        "e2e-gke-helm-nightly": False,
    }


def test_triage_skips_a_successful_job_and_keeps_a_job_whose_best_run_failed():
    successful = scan_entry([run("2", "2026-12-17T02:30:00Z", "SUCCESS")])
    recovered = scan_entry(
        [
            run("3", "2026-12-18T02:30:00Z", "SUCCESS"),
            run("2", "2026-12-17T02:30:00Z", "FAILURE"),
        ],
        name="e2e-ocp-operator-nightly",
    )

    report = triage([successful, recovered], {"2": helm_run_files()})

    assert [row["run"]["id"] for row in report["rows"]] == ["2"]


def test_triage_never_crashes_on_an_unreadable_run():
    scan = [scan_entry([run("1", "2026-12-17T02:30:00Z")])]

    report = triage(scan, {"1": FakeArtifacts(unreadable=True)})

    row = report["rows"][0]
    assert row["stage"] == "unknown"
    assert row["hint"] == "unclear"
    assert report["problems"]


def test_triage_reports_an_empty_scan_as_a_problem():
    report = triage([], {})

    assert report["rows"] == []
    assert any("no jobs" in problem for problem in report["problems"])


def test_artifact_factory_binds_the_request_timeout():
    artifacts = RC.run_artifacts_for(7)("job", "1")

    assert isinstance(artifacts, RC.RunArtifacts)
    assert artifacts.timeout == 7


def test_triage_binds_its_timeout_into_the_default_artifact_factory(monkeypatch):
    seen = []
    original = RC.run_artifacts_for

    def spy(timeout):
        seen.append(timeout)
        return original(timeout)

    monkeypatch.setattr(RC, "run_artifacts_for", spy)

    RC.triage(ANNOUNCEMENT, {"jobs": []}, timeout=11, prow=FakeProw([]))

    assert seen == [11]


def test_previous_run_is_the_immediately_older_one_whatever_the_history_order():
    passing = {
        f"{STEP}/artifacts/showcase/junit-results.xml": (
            '<testsuites><testsuite name="catalog-timestamp.spec.ts" hostname="showcase">'
            '<testcase name="Test timestamp column on Catalog \u203a Toggle CREATED AT to sort" '
            'classname="catalog-timestamp.spec.ts" time="1"/></testsuite></testsuites>'
        ),
        f"{STEP}/build-log.txt": "Using image: x\n",
        "artifacts/junit_operator.xml": JUNIT_OPERATOR,
        "prowjob_junit.xml": PROWJOB_OK,
    }
    passing.update(REPORTING_DEPLOYED)
    scan = [
        scan_entry(
            [
                run("3", "2026-12-17T02:30:00Z", "FAILURE", "older"),
                run("2", "2026-12-16T02:30:00Z", "FAILURE", "older"),
                run("1", "2026-12-15T02:30:00Z", "SUCCESS", "older"),
            ]
        )
    ]

    report = triage(
        scan,
        {"3": helm_run_files(), "2": helm_run_files(), "1": passing},
        prow_history=[
            {"id": "1", "started": "2026-12-15T02:30:00Z", "result": "SUCCESS", "url": "u1"},
            {"id": "2", "started": "2026-12-16T02:30:00Z", "result": "FAILURE", "url": "u2"},
            {"id": "3", "started": "2026-12-17T02:30:00Z", "result": "FAILURE", "url": "u3"},
        ],
    )

    row = report["rows"][0]
    assert row["hint"] == "unclear"
    assert "onset" in row["reason"]


def test_fallback_row_carries_the_same_run_keys_as_a_normal_row():
    scan = [scan_entry([run("1", "2026-12-17T02:30:00Z")])]
    broken = scan_entry([run("1", "2026-12-17T02:30:00Z")])
    del broken["repo_key"]

    normal = triage(scan, {"1": helm_run_files()})["rows"][0]
    report = triage([broken], {"1": helm_run_files()})

    assert report["rows"][0]["stage"] == "unknown"
    assert set(report["rows"][0]["run"]) == set(normal["run"])
    assert report["problems"]


@pytest.mark.parametrize("command", ["triage", "smoke-inputs"])
def test_downstream_commands_refuse_an_incomplete_announcement(command, tmp_path, capsys):
    announcement = tmp_path / "rc.json"
    announcement.write_text(
        json.dumps(
            {
                "version": "2.2.0",
                "complete": False,
                "missing": ["hub: the announcement carries no digest"],
            }
        ),
        encoding="utf-8",
    )
    argv = [command, "--announcement", str(announcement)]
    if command == "triage":
        argv += ["--scan", str(tmp_path / "scan.json")]

    code = RC.main(argv)
    captured = capsys.readouterr()

    assert code == 2
    assert captured.out == ""
    assert "incomplete" in captured.err.lower()
    assert "--normalized" in captured.err


# --- Table ---


def test_triage_table_has_the_agreed_columns():
    scan = [scan_entry([run("1", "2026-12-17T02:30:00Z")])]

    table = RC.render_triage_table(triage(scan, {"1": helm_run_files()}))

    header, separator, row = table.splitlines()[:3]
    assert header == (
        "| Job | Relevant | Result | Stage | Failing for | Recurring | Started with RC | Hint | Link |"
    )
    assert separator.startswith("|:--")
    assert row.startswith(
        f"| rhdh/{TEST} | — | FAILURE | test | 1 run(s) since 2026-12-17T02:30:00Z |"
    )
    assert "possible-blocker" in row or "unclear" in row


# --- Step graph and the stage it decides ---

# Trimmed from a real OCP 4.21 run: the pre-phase pod never started, so it left
# no artifacts and no step-graph testcase; only the alert step "failed".
PRE_PHASE_LOG = f"""\
\x1b[36mINFO\x1b[0m[2026-12-21T00:59:58Z] Running multi-stage phase pre
\x1b[36mINFO\x1b[0m[2026-12-21T01:01:14Z] Running step {TEST}-ipi-install-rbac.
\x1b[36mINFO\x1b[0m[2026-12-21T02:01:50Z] Step {TEST}-ipi-install-rbac failed after 1h0m35s.
\x1b[36mINFO\x1b[0m[2026-12-21T02:01:50Z] Step phase pre failed after 1h0m35s.
\x1b[36mINFO\x1b[0m[2026-12-21T02:01:50Z] Running multi-stage phase post
\x1b[36mINFO\x1b[0m[2026-12-21T02:01:50Z] Running step {TEST}-redhat-developer-rhdh-send-alert.
\x1b[36mINFO\x1b[0m[2026-12-21T02:03:03Z] Step {TEST}-redhat-developer-rhdh-send-alert failed after 1m13s.
\x1b[36mINFO\x1b[0m[2026-12-21T03:02:43Z] Step {TEST}-gather-must-gather succeeded after 59m39s.
"""

ALERT_ONLY_STEPS = """\
<testsuites>
<testsuite name="step graph" tests="2" skipped="0" failures="1" time="100">
<testcase name="Run multi-stage step gather-must-gather" time="10" />
<testcase name="Run multi-stage step redhat-developer-rhdh-send-alert" time="1">
<failure message="">wrapped process failed</failure>
</testcase>
</testsuite>
</testsuites>
"""

OVERLAY_JOB = (
    "periodic-ci-redhat-developer-rhdh-plugin-export-overlays-release-2.1-e2e-ocp-helm-nightly"
)
OVERLAY_STEP = f"artifacts/{TEST}/redhat-developer-rhdh-plugin-export-overlays-ocp-e2e"

# Trimmed from a real overlay run: the RHDH step died on the cluster login, then
# two gather steps failed in the post phase.
OVERLAY_SETUP_LOG = f"""\
INFO[2026-12-21T02:34:04Z] Running multi-stage phase pre
INFO[2026-12-21T02:34:04Z] Running step {TEST}-ipi-install-rbac.
INFO[2026-12-21T02:34:25Z] Step {TEST}-ipi-install-rbac succeeded after 21s.
INFO[2026-12-21T02:34:41Z] Running multi-stage phase test
INFO[2026-12-21T02:34:41Z] Running step {TEST}-redhat-developer-rhdh-plugin-export-overlays-ocp-e2e.
INFO[2026-12-21T02:40:22Z] Step {TEST}-redhat-developer-rhdh-plugin-export-overlays-ocp-e2e failed after 5m40s.
INFO[2026-12-21T02:40:22Z] Running multi-stage phase post
INFO[2026-12-21T02:40:22Z] Running step {TEST}-gather-must-gather.
INFO[2026-12-21T03:17:12Z] Step {TEST}-gather-must-gather failed after 36m50s.
INFO[2026-12-21T03:43:21Z] Step {TEST}-gather-audit-logs failed after 10m24s.
"""


def test_step_graph_reads_the_phase_of_a_step_whose_pod_never_started():
    graph = RC.step_graph(PRE_PHASE_LOG, TEST)

    assert graph == [
        {"step": "ipi-install-rbac", "phase": "pre", "failed": True},
        {"step": "redhat-developer-rhdh-send-alert", "phase": "post", "failed": True},
        {"step": "gather-must-gather", "phase": "post", "failed": False},
    ]


def test_stage_names_the_pre_phase_step_not_the_alert_that_ran_after_it():
    files = {
        "build-log.txt": PRE_PHASE_LOG,
        "artifacts/junit_operator.xml": ALERT_ONLY_STEPS,
        "prowjob_junit.xml": PROWJOB_OK,
        f"artifacts/{TEST}/redhat-developer-rhdh-send-alert/build-log.txt": "alert\n",
    }

    stage_name, reason, analysis = stage(files)

    assert stage_name == "infra"
    assert "ipi-install-rbac failed in the pre phase" in reason
    assert analysis["failed_steps"] == ["ipi-install-rbac", "redhat-developer-rhdh-send-alert"]


def test_stage_is_setup_when_the_rhdh_step_failed_before_any_test():
    files = {
        "build-log.txt": OVERLAY_SETUP_LOG,
        "prowjob_junit.xml": PROWJOB_OK,
        f"{OVERLAY_STEP}/build-log.txt": (
            "Unable to connect to the server: EOF\nERROR: Timed out waiting for cluster login\n"
        ),
        f"artifacts/{TEST}/gather-must-gather/build-log.txt": "gather\n",
    }

    analysis = RC.analyze_run(OVERLAY_JOB, run(), FakeArtifacts(files), "overlays")

    assert analysis["stage"] == "setup"
    assert "Timed out waiting for cluster login" in analysis["stage_reason"]
    assert "gather" not in analysis["stage_reason"]


def test_only_failed_post_steps_never_count_as_a_failure_before_the_rhdh_step():
    files = helm_run_files(junit=PROWJOB_OK, steps=ALERT_ONLY_STEPS)
    del files[f"{STEP}/artifacts/showcase/junit-results.xml"]

    stage_name, reason, _ = stage(files)

    assert stage_name == "infra"
    assert "only post steps failed" in reason
    assert "before the RHDH step" not in reason


def test_candidate_step_skips_the_osd_gcp_cluster_claim_step():
    test = "e2e-osd-gcp-operator-nightly"
    job = f"periodic-ci-redhat-developer-rhdh-release-2.1-{test}"
    base = f"artifacts/{test}"
    files = {
        f"{base}/redhat-developer-rhdh-osd-gcp-claim-cluster-create/build-log.txt": "claim\n",
        f"{base}/redhat-developer-rhdh-osd-gcp-helm-nightly/build-log.txt": "Using image: x\n",
        f"{base}/redhat-developer-rhdh-send-alert/build-log.txt": "alert\n",
    }

    step, _ = RC.candidate_step(job, FakeArtifacts(files))

    assert step == f"{base}/redhat-developer-rhdh-osd-gcp-helm-nightly"


# --- Which run a row is about ---


def test_triage_reports_the_rc_run_and_names_the_later_failure_beside_it():
    rc_run = run("2", "2026-12-17T14:05:00Z", "FAILURE", "rc")
    # Partial on newer builds only: it never used the RC.
    later = run("3", "2026-12-21T02:30:00Z", "FAILURE", "partial")
    later["components"] = {"hub": {"state": "newer"}, "catalog-index": {"state": "newer"}}
    entry = scan_entry([later, rc_run])
    entry["best_run"] = rc_run

    report = triage([entry], {"2": helm_run_files(), "3": {"build-log.txt": PRE_PHASE_LOG}})

    row = report["rows"][0]
    assert row["run"]["id"] == "2"
    assert row["stage"] == "test"
    assert row["latest"]["run"]["id"] == "3"
    assert row["latest"]["stage"] == "infra"
    table = RC.render_triage_table(report)
    assert "the latest run https://prow.example/3 also failed" in table


def test_a_failed_latest_run_that_used_the_rc_is_triaged_as_is():
    latest = run("3", "2026-12-18T02:30:00Z", "FAILURE", "partial")
    latest["components"] = {"hub": {"state": "rc"}, "chart": {"state": "older"}}
    earlier = run("2", "2026-12-17T02:30:00Z", "FAILURE", "rc")
    entry = scan_entry([latest, earlier])
    entry["best_run"] = earlier

    report = triage([entry], {"3": helm_run_files(), "2": helm_run_files()})

    assert report["rows"][0]["run"]["id"] == "3"
    assert report["rows"][0]["latest"] is None


# --- Onset fallback, long streaks, capped streaks ---


def test_rc_onset_falls_back_to_the_push_time_when_no_run_proves_a_build():
    window = [run("2", "2026-12-17T02:30:00Z", "FAILURE", "unverified")]
    streak = {
        "consecutive_failures": 10,
        "failing_since": "2026-12-08T00:30:00Z",
        "failing_run_id": "x",
    }

    state, reason = RC.rc_onset(window, streak, "2026-12-15T17:33:00Z")
    later, _ = RC.rc_onset(window, {**streak, "failing_since": "2026-12-16T00:30:00Z"}, None)

    assert state == "before-rc"
    assert "pushed to Quay" in reason
    assert later == "unknown"


def test_a_long_infra_streak_that_predates_the_rc_is_an_acknowledge_candidate():
    hint, reason = RC.triage_hint(
        stage="infra",
        failed_tests=[],
        flaky_tests=[],
        streak={"consecutive_failures": 10, "capped": True},
        onset_state="before-rc",
        onset_reason="",
        previous_passed=None,
    )
    short, _ = RC.triage_hint(
        stage="infra",
        failed_tests=[],
        flaky_tests=[],
        streak={"consecutive_failures": 1, "capped": False},
        onset_state="before-rc",
        onset_reason="",
        previous_passed=None,
    )

    assert hint == "acknowledge-candidate"
    assert "at least 10 runs" in reason
    assert short == "retrigger"


def test_a_long_infra_streak_that_did_not_predate_the_rc_is_unclear():
    for onset in ("after-rc", "unknown"):
        hint, _ = RC.triage_hint(
            stage="setup",
            failed_tests=[],
            flaky_tests=[],
            streak={"consecutive_failures": RC.STREAK_ACKNOWLEDGE_MIN, "capped": False},
            onset_state=onset,
            onset_reason="the failures began after the RC build first ran",
            previous_passed=None,
        )

        assert hint == "unclear"


def test_triage_uses_the_scan_push_time_for_a_job_that_proves_no_build():
    files = helm_run_files()
    runs = [
        run("3", "2026-12-18T02:30:00Z", "FAILURE", "unverified"),
        run("2", "2026-12-17T02:30:00Z", "FAILURE", "unverified"),
        run("1", "2026-12-10T02:30:00Z", "FAILURE", "unverified"),
    ]
    report = RC.triage(
        ANNOUNCEMENT,
        {"jobs": [scan_entry(runs)], "pushed": {"hub": "2026-12-15T17:33:00Z"}},
        prow=FakeProw(history(*runs)),
        make_artifacts=artifacts_for({"3": files, "2": files, "1": files}),
    )

    row = report["rows"][0]
    assert row["rc_onset"] == "before-rc"
    assert row["hint"] == "acknowledge-candidate"
    assert row["streak"]["causes"] == {"failing_tests": 3, "no_failing_test": 0}


def test_streak_is_capped_only_when_the_history_window_fills_without_a_pass():
    played = [run(str(index), f"2026-12-{10 + index:02d}T02:30:00Z") for index in range(3)]

    full = RC.history_streak(played, 3, anchor=played[-1])
    short = RC.history_streak(played, 10, anchor=played[-1])

    assert full["capped"] is True
    assert short["capped"] is False


def test_an_rhdh_step_that_left_no_artifacts_is_infra_not_a_step_before_it():
    log = f"""\
INFO[2026-12-16T00:07:34Z] Running multi-stage phase test
INFO[2026-12-16T00:07:34Z] Running step {TEST}-redhat-developer-rhdh-ocp-helm-nightly.
INFO[2026-12-16T01:08:04Z] Step {TEST}-redhat-developer-rhdh-ocp-helm-nightly failed after 1h0m29s.
"""
    files = {
        "build-log.txt": log,
        "prowjob_junit.xml": PROWJOB_OK,
        f"artifacts/{TEST}/ipi-install-rbac/build-log.txt": "ok\n",
    }

    stage_name, reason, _ = stage(files)

    assert stage_name == "infra"
    assert "without writing any artifact" in reason


def test_last_error_line_prefers_an_explicit_error_over_a_json_record():
    log = (
        "ERROR: Timed out waiting for cluster login\n"
        '[runtime] {"provider":"rds","state":"failed"}\n'
        "cleanup finished\n"
    )

    assert RC.last_error_line(log) == "ERROR: Timed out waiting for cluster login"
