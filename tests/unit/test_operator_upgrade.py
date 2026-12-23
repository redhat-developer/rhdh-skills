"""Tests for rhdh-smoke-tests operator_upgrade.py."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = (
    PROJECT_ROOT / "skills" / "release" / "rhdh-smoke-tests" / "scripts" / "operator_upgrade.py"
)
SPEC = importlib.util.spec_from_file_location("operator_upgrade", SCRIPT)
assert SPEC and SPEC.loader
UPGRADE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UPGRADE)

TARGET = "rhdh-operator.v2.1.3"
NEWER = "rhdh-operator.v2.1.4"


def _completed(args: list[str], returncode: int, stdout: str, stderr: str):
    return subprocess.CompletedProcess(["oc", *args], returncode, stdout, stderr)


def plan(
    name: str,
    *csvs: str,
    approved: bool = False,
    phase: str = "RequiresApproval",
    generation: int | None = None,
) -> dict:
    """An InstallPlan item; approving it installs the listed CSVs."""
    spec: dict = {"approved": approved, "clusterServiceVersionNames": list(csvs)}
    if generation is not None:
        spec["generation"] = generation
    return {
        "metadata": {"name": name},
        "spec": spec,
        "status": {"phase": phase},
    }


class FakeOc:
    """Scripted oc: one installplan listing per round, recorded approvals."""

    def __init__(
        self,
        listings: list[dict],
        *,
        installed: str = "",
        csv_phases: dict[str, str] | None = None,
        csv_details: dict[str, dict[str, str]] | None = None,
        csv_phase_script: list[str] | None = None,
        fail_reads: list[tuple[str, str]] | None = None,
        install_delay: int = 0,
    ) -> None:
        self.listings = listings
        self.installed = installed
        self.csv_phases = dict(csv_phases or {})
        self.csv_details = dict(csv_details or {})
        self.csv_phase_script = list(csv_phase_script or [])
        self.csv_reads = 0
        self.fail_reads = list(fail_reads or [])
        self.csvs_by_plan = {
            item["metadata"]["name"]: item["spec"]["clusterServiceVersionNames"]
            for listing in listings
            for item in listing["items"]
        }
        self.install_delay = install_delay
        self.install_at: int | None = None
        self.pending_install = ""
        self.plan_rounds = 0
        self.reads: list[list[str]] = []
        self.approved: list[str] = []

    def _install(self) -> None:
        self.installed = self.pending_install
        self.pending_install = ""
        if self.installed:
            self.csv_phases[self.installed] = "Succeeded"

    def __call__(self, oc: str, args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
        self.reads.append(args)
        verb, resource = args[2], args[3]
        if verb == "patch":
            name = args[4]
            self.approved.append(name)
            # the cluster persists the approval, so later listings show it
            for listing in self.listings:
                for item in listing["items"]:
                    if item["metadata"]["name"] == name:
                        item["spec"]["approved"] = True
            csvs = self.csvs_by_plan.get(name) or []
            self.pending_install = csvs[0] if csvs else ""
            self.install_at = self.plan_rounds + self.install_delay
            if self.install_delay == 0:
                self._install()
            return _completed(args, 0, "", "")
        failure = next(
            (err for needle, err in self.fail_reads for arg in args if needle in arg), None
        )
        if failure is not None:
            return _completed(args, 1, "", failure)
        if resource == "installplan":
            listing = self.listings[min(self.plan_rounds, len(self.listings) - 1)]
            self.plan_rounds += 1
            if self.pending_install and self.install_at is not None:
                if self.plan_rounds >= self.install_at:
                    self._install()
            return _completed(args, 0, json.dumps(listing), "")
        if resource.startswith("csv/"):
            name = resource.split("/", 1)[1]
            if self.csv_phase_script:
                index = min(self.csv_reads, len(self.csv_phase_script) - 1)
                phase = self.csv_phase_script[index]
                self.csv_reads += 1
            else:
                phase = self.csv_phases.get(name)
            if phase is None:
                return _completed(
                    args,
                    1,
                    "",
                    f'Error from server (NotFound): csvs.operators.coreos.com "{name}" not found',
                )
            status = {"phase": phase}
            status.update(self.csv_details.get(name) or {})
            return _completed(
                args, 0, json.dumps({"metadata": {"name": name}, "status": status}), ""
            )
        if resource.startswith("subscription/"):
            return _completed(args, 0, self.installed, "")
        raise AssertionError(args)


class Clock:
    """A monotonic clock that advances on every read, so waiting terminates."""

    def __init__(self, step: float = 1.0) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


class FakeClock:
    """A clock the test advances explicitly, or through the recorded sleeps."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def wait(monkeypatch, cluster: FakeOc, *, wait_seconds: int = 900, clock=None):
    """Drive wait_for_target against the fake cluster and record sleeps."""
    sleeps: list[float] = []
    clock = clock or Clock()

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        advance = getattr(clock, "advance", None)
        if advance is not None:
            advance(seconds)

    monkeypatch.setattr(UPGRADE, "run_oc", cluster)
    code = UPGRADE.wait_for_target(
        "oc",
        "rhdh-operator",
        "rhdh",
        TARGET,
        wait_seconds=wait_seconds,
        poll_seconds=10.0,
        sleep=sleep,
        clock=clock,
    )
    return code, sleeps


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_script_exists() -> None:
    assert SCRIPT.is_file()


def test_subscription_patch_omits_empty_starting_csv() -> None:
    assert UPGRADE.subscription_patch("fast-1.10", None) == {"spec": {"channel": "fast-1.10"}}
    assert UPGRADE.subscription_patch("fast-1.10", "rhdh-operator.v1.10.4") == {
        "spec": {"channel": "fast-1.10", "startingCSV": "rhdh-operator.v1.10.4"},
    }


def test_subscription_patch_includes_source_only_when_given() -> None:
    assert UPGRADE.subscription_patch("fast-2.1", None) == {"spec": {"channel": "fast-2.1"}}
    assert UPGRADE.subscription_patch(
        "fast-2.1", None, "redhat-operators", "openshift-marketplace"
    ) == {
        "spec": {
            "channel": "fast-2.1",
            "source": "redhat-operators",
            "sourceNamespace": "openshift-marketplace",
        },
    }
    assert UPGRADE.subscription_patch("fast-2.1", None, "redhat-operators") == {
        "spec": {"channel": "fast-2.1", "source": "redhat-operators"},
    }


def test_newest_unapproved_installplan_prefers_highest_generation() -> None:
    payload = {
        "items": [
            {
                "metadata": {"name": "old", "creationTimestamp": "2026-12-01T00:00:00Z"},
                "spec": {"approved": False, "generation": 1},
            },
            {
                "metadata": {"name": "new", "creationTimestamp": "2026-11-01T00:00:00Z"},
                "spec": {"approved": False, "generation": 3},
            },
            {
                "metadata": {"name": "done", "creationTimestamp": "2026-12-18T00:00:00Z"},
                "spec": {"approved": True, "generation": 9},
            },
        ]
    }
    assert UPGRADE.newest_unapproved_installplan(payload) == "new"


def test_newest_unapproved_installplan_breaks_generation_ties_by_timestamp() -> None:
    payload = {
        "items": [
            {
                "metadata": {"name": "earlier", "creationTimestamp": "2026-12-01T00:00:00Z"},
                "spec": {"approved": False, "generation": 2},
            },
            {
                "metadata": {"name": "later", "creationTimestamp": "2026-12-02T00:00:00Z"},
                "spec": {"approved": False, "generation": 2},
            },
        ]
    }
    assert UPGRADE.newest_unapproved_installplan(payload) == "later"


def test_newest_unapproved_installplan_none_when_all_approved() -> None:
    payload = {"items": [{"metadata": {"name": "done"}, "spec": {"approved": True}}]}
    assert UPGRADE.newest_unapproved_installplan(payload) is None
    assert UPGRADE.newest_unapproved_installplan(None) is None


def test_newest_unapproved_installplan_for_target_skips_other_csvs_and_approved_plans() -> None:
    payload = {
        "items": [
            plan("older-target", TARGET, generation=1),
            plan("newer-target", TARGET, generation=2),
            plan("head", NEWER, generation=5),
            plan("approved-target", TARGET, approved=True, generation=9),
        ]
    }
    assert UPGRADE.newest_unapproved_installplan_for_target(payload, TARGET) == "newer-target"
    assert UPGRADE.newest_unapproved_installplan_for_target(payload, "rhdh-operator.v2.2.0") is None
    assert UPGRADE.newest_unapproved_installplan_for_target(None, TARGET) is None


def test_approved_plan_for_target_ignores_pending_failed_and_other_plans() -> None:
    payload = {
        "items": [
            plan("pending-target", TARGET),
            plan("failed-target", TARGET, approved=True, phase="Failed"),
            plan("approved-head", NEWER, approved=True),
        ]
    }
    assert UPGRADE.approved_plan_for_target(payload, TARGET) is None
    payload["items"].append(plan("installing-target", TARGET, approved=True))
    assert UPGRADE.approved_plan_for_target(payload, TARGET) == "installing-target"
    assert UPGRADE.approved_plan_for_target(None, TARGET) is None


def test_failed_plans_for_target_matches_csv_reference() -> None:
    payload = {
        "items": [
            {
                "metadata": {"name": "failed-target"},
                "spec": {"clusterServiceVersionNames": ["rhdh-operator.v2.1.3"]},
                "status": {"phase": "Failed"},
            },
            {
                "metadata": {"name": "failed-other"},
                "spec": {"clusterServiceVersionNames": ["rhdh-operator.v2.1.2"]},
                "status": {"phase": "Failed"},
            },
            {
                "metadata": {"name": "pending-target"},
                "spec": {"clusterServiceVersionNames": ["rhdh-operator.v2.1.3"]},
                "status": {"phase": "Incomplete"},
            },
        ]
    }
    assert UPGRADE.failed_plans_for_target(payload, "rhdh-operator.v2.1.3") == ["failed-target"]
    assert UPGRADE.failed_plans_for_target(payload, "rhdh-operator.v2.1.4") == []
    assert UPGRADE.failed_plans_for_target(None, "rhdh-operator.v2.1.3") == []


def test_unapproved_installplans_only_explicit_false() -> None:
    payload = {
        "items": [
            {"metadata": {"name": "skip-approved"}, "spec": {"approved": True}},
            {"metadata": {"name": "skip-missing"}, "spec": {}},
            {"metadata": {"name": "need-approve"}, "spec": {"approved": False}},
        ]
    }
    assert UPGRADE.unapproved_installplans(payload) == ["need-approve"]
    assert UPGRADE.unapproved_installplans(None) == []


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_prints_usage_and_exits_zero(flag: str) -> None:
    result = _run(flag)
    assert result.returncode == 0
    assert "usage:" in result.stdout.lower()
    assert "--channel" in result.stdout
    assert "--target-csv" in result.stdout


def test_missing_channel_exits_two() -> None:
    result = _run()
    assert result.returncode == 2
    assert "--channel" in result.stderr


def test_unknown_option_exits_two() -> None:
    result = _run("--channel", "fast", "--not-a-real-flag")
    assert result.returncode == 2
    assert "unrecognized arguments" in result.stderr


def test_dry_run_prints_patch_and_skips_oc() -> None:
    result = _run(
        "--dry-run",
        "--json",
        "--channel",
        "fast-1.10",
        "--starting-csv",
        "rhdh-operator.v1.10.4",
    )
    assert result.returncode == 0
    assert "patch subscription rhdh" in result.stdout
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload["dryRun"] is True
    assert payload["channel"] == "fast-1.10"
    assert payload["startingCSV"] == "rhdh-operator.v1.10.4"
    assert "source" not in payload
    assert payload["targetCSV"] is None


def test_dry_run_reports_source_and_target() -> None:
    result = _run(
        "--dry-run",
        "--json",
        "--channel",
        "fast-1.11",
        "--target-csv",
        "rhdh-operator.v1.11.0",
        "--source",
        "redhat-operators",
        "--source-namespace",
        "openshift-marketplace",
    )
    assert result.returncode == 0
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload["source"] == "redhat-operators"
    assert payload["sourceNamespace"] == "openshift-marketplace"
    assert payload["targetCSV"] == "rhdh-operator.v1.11.0"
    patch = next(line for line in result.stdout.splitlines() if "patch subscription" in line)
    assert "redhat-operators" in patch
    assert "startingCSV" not in patch


def test_plan_csv_names_reads_the_named_plan() -> None:
    payload = {"items": [plan("a", TARGET), {"metadata": {"name": "b"}, "spec": {}}]}
    assert UPGRADE.plan_csv_names(payload, "a") == [TARGET]
    assert UPGRADE.plan_csv_names(payload, "b") == []
    assert UPGRADE.plan_csv_names(payload, "missing") == []


def test_wait_for_target_approves_the_plan_that_installs_the_target(monkeypatch, capsys) -> None:
    cluster = FakeOc([{"items": []}, {"items": [plan("plan-a", TARGET)]}])

    code, sleeps = wait(monkeypatch, cluster)

    assert code == 0
    assert cluster.approved == ["plan-a"]
    assert sleeps == [10.0, 10.0]
    assert "approving InstallPlan plan-a" in capsys.readouterr().out


def test_wait_for_target_approves_the_target_plan_not_a_newer_head_plan(
    monkeypatch, capsys
) -> None:
    """With startingCSV, OLM creates the initial and the head plan in one round."""
    cluster = FakeOc(
        [
            {
                "items": [
                    plan("plan-target", TARGET, generation=1),
                    plan("plan-head", NEWER, generation=2),
                ]
            }
        ]
    )

    code, sleeps = wait(monkeypatch, cluster)

    assert code == 0
    assert cluster.approved == ["plan-target"]
    assert sleeps == [10.0]
    captured = capsys.readouterr()
    assert "approving InstallPlan plan-target" in captured.out
    assert "refusing" not in captured.err


def test_wait_for_target_waits_out_a_pending_head_plan_while_the_target_installs(
    monkeypatch, capsys
) -> None:
    """The head plan stays unapproved beside the approved target plan for the install."""
    cluster = FakeOc(
        [
            {
                "items": [
                    plan("plan-target", TARGET, generation=1),
                    plan("plan-head", NEWER, generation=2),
                ]
            }
        ],
        install_delay=3,
    )

    code, sleeps = wait(monkeypatch, cluster)

    assert code == 0
    assert cluster.approved == ["plan-target"]
    assert len(sleeps) == 4
    assert "refusing" not in capsys.readouterr().err


def test_wait_for_target_refuses_a_non_target_plan_after_the_grace(monkeypatch, capsys) -> None:
    """The same non-target plan is refused once it has been newest for 90s."""
    cluster = FakeOc([{"items": [plan("plan-head", NEWER)]}])

    code, sleeps = wait(monkeypatch, cluster, clock=FakeClock())

    assert code == 1
    assert cluster.approved == []
    assert cluster.plan_rounds == 10
    assert sleeps == [10.0] * 9
    err = capsys.readouterr().err
    assert f"InstallPlan plan-head resolves {NEWER}, not {TARGET}" in err
    assert "refusing to approve" in err
    assert "intermediate hop" in err
    assert err.count("rechecking for 90s before refusing") == 1


def test_wait_for_target_does_not_refuse_a_non_target_plan_within_the_grace(
    monkeypatch, capsys
) -> None:
    """A non-target plan that is newest for 30s must not be refused."""
    cluster = FakeOc(
        [
            {"items": [plan("plan-stale", NEWER)]},
            {"items": [plan("plan-stale", NEWER)]},
            {"items": [plan("plan-stale", NEWER)]},
            {"items": [plan("plan-stale", NEWER)]},
            {"items": [plan("plan-target", TARGET)]},
        ]
    )

    code, sleeps = wait(monkeypatch, cluster, clock=FakeClock())

    assert code == 0
    assert cluster.approved == ["plan-target"]
    err = capsys.readouterr().err
    assert err.count("rechecking for 90s before refusing") == 1
    assert "refusing to approve" not in err


def test_wait_for_target_waits_out_a_stale_plan_then_approves_the_target(
    monkeypatch, capsys
) -> None:
    """A stale plan that is newest for one poll must not block the target."""
    cluster = FakeOc(
        [
            {"items": [plan("plan-stale", NEWER)]},
            {"items": [plan("plan-target", TARGET)]},
        ]
    )

    code, sleeps = wait(monkeypatch, cluster, clock=FakeClock())

    assert code == 0
    assert cluster.approved == ["plan-target"]
    assert sleeps == [10.0, 10.0]
    captured = capsys.readouterr()
    assert "rechecking for 90s before refusing" in captured.err
    assert "refusing to approve" not in captured.err
    assert "approving InstallPlan plan-target" in captured.out


def test_wait_for_target_gives_a_reappearing_plan_a_fresh_grace(monkeypatch, capsys) -> None:
    """Nothing pending resets the grace, so a reappearing plan is not refused at once."""
    cluster = FakeOc(
        [
            {"items": [plan("plan-stale", NEWER)]},
            {"items": []},
            {"items": [plan("plan-stale", NEWER)]},
            {"items": [plan("plan-target", TARGET)]},
        ]
    )

    code, sleeps = wait(monkeypatch, cluster, clock=FakeClock())

    assert code == 0
    assert cluster.approved == ["plan-target"]
    err = capsys.readouterr().err
    assert err.count("rechecking for 90s before refusing") == 2
    assert "refusing to approve" not in err


def test_wait_for_target_reports_a_failed_plan_with_remediation(monkeypatch, capsys) -> None:
    cluster = FakeOc([{"items": [plan("plan-bad", TARGET, phase="Failed")]}])

    code, sleeps = wait(monkeypatch, cluster)

    assert code == 1
    assert cluster.approved == []
    assert sleeps == []
    err = capsys.readouterr().err
    assert "InstallPlan plan-bad is Failed" in err
    assert "oc -n rhdh-operator delete installplan plan-bad" in err
    assert "and re-run to force a fresh resolution" in err


def test_wait_for_target_succeeds_when_the_target_is_already_installed(monkeypatch) -> None:
    cluster = FakeOc(
        [{"items": [plan("plan-bad", TARGET, phase="Failed")]}],
        installed=TARGET,
        csv_phases={TARGET: "Succeeded"},
    )

    code, sleeps = wait(monkeypatch, cluster)

    assert code == 0
    assert cluster.approved == []
    assert cluster.plan_rounds == 0
    assert sleeps == []


def test_wait_for_target_tolerates_a_transient_csv_failure(monkeypatch, capsys) -> None:
    """OLM can mark the CSV Failed briefly while it installs."""
    cluster = FakeOc(
        [{"items": [plan("plan-target", TARGET)]}],
        csv_phase_script=["Pending", "Failed", "Failed", "Succeeded"],
    )

    code, sleeps = wait(monkeypatch, cluster, clock=FakeClock())

    assert code == 0
    assert cluster.approved == ["plan-target"]
    assert sleeps == [10.0, 10.0, 10.0]
    assert "is Failed" not in capsys.readouterr().err


def test_wait_for_target_fails_when_the_target_csv_stays_failed(monkeypatch, capsys) -> None:
    cluster = FakeOc(
        [{"items": [plan("plan-target", TARGET)]}],
        csv_phase_script=["Pending", "Failed"],
        csv_details={TARGET: {"reason": "InstallFailed", "message": "CSV install failed"}},
    )

    code, sleeps = wait(monkeypatch, cluster, clock=FakeClock())

    assert code == 1
    assert cluster.approved == ["plan-target"]
    assert sleeps == [10.0] * 13
    err = capsys.readouterr().err
    assert f"CSV {TARGET} is Failed" in err
    assert "reason=InstallFailed" in err
    assert "message=CSV install failed" in err
    assert "still Failed after 120s" in err


def test_wait_for_target_resets_the_csv_failed_grace_when_it_recovers(monkeypatch) -> None:
    """Failed for 60s, Pending for one poll, Failed again: the grace restarts."""
    cluster = FakeOc(
        [{"items": [plan("plan-target", TARGET)]}],
        csv_phase_script=["Failed"] * 7 + ["Pending"] + ["Failed"] * 6 + ["Succeeded"],
    )

    code, _sleeps = wait(monkeypatch, cluster, clock=FakeClock())

    assert code == 0
    assert cluster.approved == ["plan-target"]


def test_wait_for_target_times_out_with_the_installed_csv(monkeypatch, capsys) -> None:
    cluster = FakeOc([{"items": []}])

    code, sleeps = wait(monkeypatch, cluster, wait_seconds=5, clock=Clock(step=2.0))

    assert code == 1
    assert sleeps == [10.0, 10.0]
    err = capsys.readouterr().err
    assert f"rhdh-operator/rhdh did not reach {TARGET} within 5s (installedCSV=none)" in err


@pytest.mark.parametrize(
    "failure",
    [
        ("subscription/", "error: You must be logged in to the server (Unauthorized)"),
        ("installplan", "Error from server (Forbidden): installplans is forbidden"),
    ],
)
def test_wait_for_target_fails_fast_on_an_oc_error(monkeypatch, capsys, failure) -> None:
    cluster = FakeOc([{"items": []}], fail_reads=[failure])

    code, sleeps = wait(monkeypatch, cluster)

    assert code == 1
    assert cluster.approved == []
    assert sleeps == []
    assert failure[1] in capsys.readouterr().err
