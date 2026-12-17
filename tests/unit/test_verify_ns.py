"""Tests for rhdh-smoke-tests verify_ns.py."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = PROJECT_ROOT / "skills" / "release" / "rhdh-smoke-tests" / "scripts" / "verify_ns.py"
SPEC = importlib.util.spec_from_file_location("verify_ns", SCRIPT)
assert SPEC and SPEC.loader
VERIFY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VERIFY)


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_script_exists() -> None:
    assert SCRIPT.is_file()


def test_guest_token_prefers_backstage_identity() -> None:
    assert VERIFY.guest_token({"backstageIdentity": {"token": "abc"}, "token": "other"}) == "abc"
    assert VERIFY.guest_token({"token": "xyz"}) == "xyz"
    assert VERIFY.guest_token("not-json") == ""
    assert VERIFY.guest_token(None) == ""


def test_packages_len_prefers_total_items() -> None:
    assert VERIFY.packages_len({"totalItems": 59, "items": [{}]}) == 59
    assert VERIFY.packages_len({"totalItems": "59", "items": []}) == 59
    assert VERIFY.packages_len({"items": [1, 2, 3]}) == 3
    assert VERIFY.packages_len([{}, {}]) == 2
    assert VERIFY.packages_len(None) == 0
    assert VERIFY.packages_len("not-json") == 0


@pytest.mark.parametrize(
    "line",
    [
        "integrity: sha256:9f401be3c1d2e4f5a6b7c8d9e0f1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9",
        "integrity: sha512-abc403def0123456789abcdef0123456789abcdef",
        "downloaded 401 of 512 packages",
    ],
)
def test_plugin_auth_ignores_digests_and_counts(line: str) -> None:
    assert VERIFY.PLUGIN_AUTH_RE.search(line) is None


@pytest.mark.parametrize(
    "line",
    [
        "HTTP 401 Unauthorized",
        "request failed with status code 403",
        "status_code=401",
        "npm error code E401",
        "401 Forbidden",
        "Error: Forbidden",
    ],
)
def test_plugin_auth_matches_real_auth_failures(line: str) -> None:
    assert VERIFY.PLUGIN_AUTH_RE.search(line)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("redhat-developer-hub", True),
        ("developer-hub", True),
        ("backstage-redhat-developer-hub", True),
        ("redhat-developer-hub-postgresql", True),
        ("rhdh-operator", False),
    ],
)
def test_deploy_re_matches_hub_deployments(name: str, expected: bool) -> None:
    assert bool(VERIFY.DEPLOY_RE.search(name)) is expected


def test_pod_pending_flags_phase_and_unschedulable() -> None:
    pods = {
        "items": [
            {"metadata": {"name": "running"}, "status": {"phase": "Running"}},
            {"metadata": {"name": "starting"}, "status": {"phase": "Pending"}},
            {
                "metadata": {"name": "unschedulable"},
                "status": {
                    "phase": "Running",
                    "conditions": [{"type": "PodScheduled", "reason": "Unschedulable"}],
                },
            },
        ]
    }
    assert VERIFY.pod_pending(pods) == ["starting", "unschedulable"]
    assert VERIFY.pod_pending(None) == []
    assert VERIFY.pod_pending("not-json") == []


@pytest.mark.parametrize(
    ("failures", "elapsed", "wait_seconds", "expected"),
    [
        (["no-guest-token"], 0, 600, True),
        (["packages-low"], 599, 600, True),
        (["pod-pending"], 600, 600, False),
        (["packages-low"], 601, 600, False),
        ([], 0, 600, False),
        (["bad-pod"], 0, 600, False),
        (["plugin-auth"], 0, 600, False),
        (["bad-pod", "no-guest-token"], 0, 600, False),
    ],
)
def test_should_retry_only_while_startup_can_clear(
    failures: list[str], elapsed: float, wait_seconds: int, expected: bool
) -> None:
    assert VERIFY.should_retry(failures, elapsed, wait_seconds) is expected


def test_plugin_auth_fails_fast() -> None:
    """A 401/403 in the plugin log must not wait out --wait-seconds."""
    assert VERIFY.should_retry(["plugin-auth"], 0, 600) is False
    assert VERIFY.should_retry(["plugin-auth", "no-guest-token"], 0, 600) is False


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_prints_usage_and_exits_zero(flag: str) -> None:
    result = _run(flag)
    assert result.returncode == 0
    assert "usage:" in result.stdout.lower()
    assert "--namespace" in result.stdout


def test_missing_namespace_exits_two() -> None:
    result = _run()
    assert result.returncode == 2
    assert "--namespace" in result.stderr


def test_unknown_option_exits_two() -> None:
    result = _run("--namespace", "ns", "--not-a-real-flag")
    assert result.returncode == 2
    assert "unrecognized arguments" in result.stderr
