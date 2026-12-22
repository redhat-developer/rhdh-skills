"""Tests for rhdh-smoke-tests verify_ns.py."""

from __future__ import annotations

import importlib.util
import json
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


def _completed(args: list[str], returncode: int, stdout: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["oc", *args], returncode, stdout, "")


def test_script_exists() -> None:
    assert SCRIPT.is_file()


def test_guest_token_prefers_backstage_identity() -> None:
    assert VERIFY.guest_token({"backstageIdentity": {"token": "abc"}, "token": "other"}) == "abc"
    assert VERIFY.guest_token({"token": "xyz"}) == "xyz"
    assert VERIFY.guest_token("not-json") == ""
    assert VERIFY.guest_token(None) == ""


def test_guest_user_reads_the_identity_ref() -> None:
    assert (
        VERIFY.guest_user(
            {"backstageIdentity": {"identity": {"userEntityRef": "user:development/guest"}}}
        )
        == "user:development/guest"
    )
    assert VERIFY.guest_user({"backstageIdentity": {"token": "abc"}}) == ""
    assert VERIFY.guest_user({"token": "abc"}) == ""
    assert VERIFY.guest_user(None) == ""


def test_guest_probe_returns_the_guest_identity(monkeypatch) -> None:
    refresh = {
        "backstageIdentity": {
            "identity": {"type": "user", "userEntityRef": "user:development/guest"},
            "token": "jwt",
        }
    }

    def fake_http(url: str, **_kwargs) -> str:
        if url.endswith("/api/auth/guest/refresh"):
            return json.dumps(refresh)
        return json.dumps({"totalItems": 59})

    monkeypatch.setattr(VERIFY, "http_body", fake_http)

    assert VERIFY.guest_probe("https://rhdh.example.com", 1) == (
        59,
        [],
        "user:development/guest",
    )
    assert VERIFY.guest_probe("https://rhdh.example.com", 100) == (
        59,
        ["packages-low"],
        "user:development/guest",
    )


def test_guest_probe_reports_a_missing_token(monkeypatch) -> None:
    monkeypatch.setattr(VERIFY, "http_body", lambda url, **_: "")
    assert VERIFY.guest_probe("https://rhdh.example.com", 1) == (0, ["no-guest-token"], "")


def test_emit_result_prints_the_guest_user(capsys) -> None:
    VERIFY.emit_result(
        as_json=False,
        namespace="smoke",
        url="https://rhdh.example.com",
        deploy="developer-hub",
        packages=59,
        guest_user_ref="user:development/guest",
        failures=[],
    )

    out = capsys.readouterr().out
    assert "Guest: ok (user:development/guest)" in out
    assert "ok: true" in out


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


def _pods(
    *, containers: list[dict] | None = None, init_containers: list[dict] | None = None
) -> dict:
    status: dict = {}
    if containers is not None:
        status["containerStatuses"] = containers
    if init_containers is not None:
        status["initContainerStatuses"] = init_containers
    return {"items": [{"metadata": {"name": "hub"}, "status": status}]}


@pytest.mark.parametrize(
    ("container", "expected"),
    [
        (
            {"ready": False, "state": {"waiting": {"reason": "ImagePullBackOff"}}},
            ["ImagePullBackOff"],
        ),
        (
            {"ready": False, "state": {"waiting": {"reason": "ErrImagePull"}}},
            ["ErrImagePull"],
        ),
        (
            {"ready": False, "state": {"waiting": {"reason": "CrashLoopBackOff"}}},
            ["CrashLoopBackOff"],
        ),
        (
            {"ready": False, "state": {"terminated": {"reason": "OOMKilled"}}},
            ["OOMKilled"],
        ),
        ({"ready": False, "state": {"terminated": {"reason": "Completed"}}}, []),
        ({"ready": False, "state": {"waiting": {"reason": "ContainerCreating"}}}, []),
    ],
)
def test_pod_fault_reads_current_container_state(container: dict, expected: list[str]) -> None:
    assert VERIFY.pod_fault(_pods(containers=[container])) == expected


def test_pod_fault_flags_last_state_only_for_regular_containers_not_ready() -> None:
    not_ready = _pods(
        containers=[
            {
                "ready": False,
                "state": {"running": {}},
                "lastState": {"terminated": {"reason": "OOMKilled"}},
            }
        ]
    )
    ready = _pods(
        containers=[
            {
                "ready": True,
                "state": {"running": {}},
                "lastState": {"terminated": {"reason": "OOMKilled"}},
            }
        ]
    )

    assert VERIFY.pod_fault(not_ready) == ["OOMKilled"]
    assert VERIFY.pod_fault(ready) == []


def test_pod_fault_ignores_an_init_container_that_recovered() -> None:
    """install-dynamic-plugins OOMKilled once, then Completed on retry."""
    pods = _pods(
        init_containers=[
            {
                "name": "install-dynamic-plugins",
                "ready": True,
                "state": {"terminated": {"reason": "Completed"}},
                "lastState": {"terminated": {"reason": "OOMKilled"}},
            }
        ]
    )

    assert VERIFY.pod_fault(pods) == []


def test_pod_fault_reads_init_container_current_state() -> None:
    pods = _pods(
        init_containers=[
            {"ready": False, "state": {"waiting": {"reason": "ImagePullBackOff"}}},
        ]
    )

    assert VERIFY.pod_fault(pods) == ["ImagePullBackOff"]


def test_pod_fault_dedupes_reasons_across_containers() -> None:
    pods = _pods(
        containers=[
            {
                "ready": False,
                "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                "lastState": {"terminated": {"reason": "OOMKilled"}},
            },
            {"ready": False, "state": {"waiting": {"reason": "CrashLoopBackOff"}}},
        ]
    )

    assert VERIFY.pod_fault(pods) == ["CrashLoopBackOff", "OOMKilled"]


def test_pod_fault_handles_bad_payloads() -> None:
    assert VERIFY.pod_fault(None) == []
    assert VERIFY.pod_fault("not-json") == []
    assert VERIFY.pod_fault({"items": [{"status": {"containerStatuses": ["bad"]}}]}) == []


class FakeCluster:
    """Scripted oc for main(): each pods JSON read consumes the next payload."""

    def __init__(self, pod_payloads: list[dict]) -> None:
        self.pod_payloads = list(pod_payloads)
        self.pod_reads = 0

    def __call__(self, oc: str, args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["get", "ns"]:
            return _completed(args, 0, "namespace/smoke\n")
        if "logs" in args:
            return _completed(args, 0, "")
        if "deploy" in args:
            return _completed(args, 0, "developer-hub\n")
        if "route" in args:
            return _completed(args, 0, "developer-hub-smoke.apps.example.com\n")
        if "pods" in args:
            self.pod_reads += 1
            index = min(self.pod_reads - 1, len(self.pod_payloads) - 1)
            return _completed(args, 0, json.dumps(self.pod_payloads[index]))
        raise AssertionError(args)


def test_main_fails_fast_when_an_init_container_faults_during_the_wait(monkeypatch, capsys) -> None:
    """A fault that appears after the first check must not be retried as pod-pending."""
    fault = _pods(
        init_containers=[
            {"ready": False, "state": {"waiting": {"reason": "ImagePullBackOff"}}},
        ]
    )
    cluster = FakeCluster([{"items": []}, fault])
    refresh = {
        "backstageIdentity": {
            "identity": {"userEntityRef": "user:development/guest"},
            "token": "jwt",
        }
    }

    def fake_http(url: str, **_kwargs) -> str:
        if url.endswith("/api/auth/guest/refresh"):
            return json.dumps(refresh)
        return json.dumps({"totalItems": 59})

    monkeypatch.setattr(VERIFY, "run_oc", cluster)
    monkeypatch.setattr(VERIFY.shutil, "which", lambda _name: "/usr/bin/oc")
    monkeypatch.setattr(VERIFY, "http_body", fake_http)

    code = VERIFY.main(["-n", "smoke", "--json"])
    out, err = capsys.readouterr()

    assert code == 1
    assert cluster.pod_reads == 2
    payload = json.loads(out)
    assert payload["failures"] == ["bad-pod"]
    assert payload["guest"] == {"ok": True, "userEntityRef": "user:development/guest"}
    assert "bad pod reason in smoke" in err
    assert "ImagePullBackOff" in err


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


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://rhdh.example.com", True),
        ("https://rhdh.example.com/api/auth/guest/refresh", True),
        ("http://rhdh.example.com", False),
        ("file:///etc/passwd", False),
        ("ftp://rhdh.example.com", False),
        ("https://", False),
        ("", False),
    ],
)
def test_is_https_url_accepts_only_a_hosted_https_url(url: str, expected: bool) -> None:
    assert VERIFY.is_https_url(url) is expected


def test_http_body_refuses_a_non_https_url(monkeypatch) -> None:
    def fail(*_args, **_kwargs):
        raise AssertionError("urlopen must not be reached for a non-https URL")

    monkeypatch.setattr(VERIFY.urllib.request, "urlopen", fail)

    assert VERIFY.http_body("file:///etc/passwd") == ""
    assert VERIFY.http_body("http://rhdh.example.com/api/auth/guest/refresh", method="POST") == ""


def test_main_uses_an_https_url_argument(monkeypatch, capsys) -> None:
    cluster = FakeCluster([{"items": []}])
    requested: list[str] = []
    refresh = {
        "backstageIdentity": {
            "identity": {"userEntityRef": "user:development/guest"},
            "token": "jwt",
        }
    }

    def fake_http(url: str, **_kwargs) -> str:
        requested.append(url)
        if url.endswith("/api/auth/guest/refresh"):
            return json.dumps(refresh)
        return json.dumps({"totalItems": 59})

    monkeypatch.setattr(VERIFY, "run_oc", cluster)
    monkeypatch.setattr(VERIFY.shutil, "which", lambda _name: "/usr/bin/oc")
    monkeypatch.setattr(VERIFY, "http_body", fake_http)

    code = VERIFY.main(["-n", "smoke", "--url", "https://rhdh.example.com", "--json"])
    out, _err = capsys.readouterr()

    assert code == 0
    assert json.loads(out)["url"] == "https://rhdh.example.com"
    assert requested and all(url.startswith("https://rhdh.example.com/") for url in requested)


def test_main_rejects_a_non_https_url(monkeypatch, capsys) -> None:
    cluster = FakeCluster([{"items": []}])

    def fail(*_args, **_kwargs):
        raise AssertionError("no request for a rejected --url")

    monkeypatch.setattr(VERIFY, "run_oc", cluster)
    monkeypatch.setattr(VERIFY.shutil, "which", lambda _name: "/usr/bin/oc")
    monkeypatch.setattr(VERIFY, "http_body", fail)

    code = VERIFY.main(["-n", "smoke", "--url", "http://rhdh.example.com", "--json"])
    out, err = capsys.readouterr()

    assert code == 1
    assert json.loads(out)["failures"] == ["no-url"]
    assert "--url must be an https URL" in err
