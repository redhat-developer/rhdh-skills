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

    assert search["terms"][0] == "e2e-eks-operator-nightly"
    assert "EKS operator nightly" in search["terms"]
    assert "showcase-runtime" in search["terms"]
    assert "Keycloak login timeout" in search["terms"]
    assert search["jql"].startswith("project = RHDHBUGS AND labels = ci-fail")
    assert 'text ~ "\\"EKS operator nightly\\""' in search["jql"]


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
    assert search["jql"].endswith("(statusCategory != Done OR resolved >= -30d)")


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
