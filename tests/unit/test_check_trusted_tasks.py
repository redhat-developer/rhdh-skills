"""Tests for rhdh-konflux-tasks check-trusted-tasks.sh."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = (
    PROJECT_ROOT / "skills" / "ci" / "rhdh-konflux-tasks" / "scripts" / "check-trusted-tasks.sh"
)
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "check_trusted_tasks"
NOW = "2026-08-27T00:00:00Z"


def _cmd(script: Path, *args: str) -> list[str]:
    if os.name == "nt":
        pytest.skip("bash required")
    return [str(script), *args]


def _run(*args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    if not shutil.which("jq"):
        pytest.skip("jq is required")
    return subprocess.run(
        _cmd(SCRIPT, *args),
        capture_output=True,
        text=True,
        check=check,
    )


def _run_env(
    env: dict[str, str], *args: str
) -> subprocess.CompletedProcess[str]:
    """Run the script with an overridden environment (stub skopeo on PATH)."""
    if not shutil.which("jq"):
        pytest.skip("jq is required")
    return subprocess.run(
        _cmd(SCRIPT, *args),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


STUB_TAGS_REGNEW = ["0.5", "0.5.1", "0.5.1-0", "latest", "unknown"]
STUB_TAGS_LAGGED = ["0.4", "0.4.1", "0.4.1-0", "latest", "unknown"]
STUB_DIGEST = "sha256:" + "b" * 64
OLD_DIGEST = "sha256:" + "a" * 64


def _write_stub_skopeo(directory: Path) -> None:
    """A skopeo stub: list-tags per task, inspect returns STUB_DIGEST."""
    stub = directory / "skopeo"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'case "$1" in\n'
        "  list-tags)\n"
        '    case "$2" in\n'
        "      *task-regnew*)"
        f' printf \'{{"Name":"x","Tags":{json.dumps(STUB_TAGS_REGNEW)}}}\';;\n'
        "      *)"
        f' printf \'{{"Name":"x","Tags":{json.dumps(STUB_TAGS_LAGGED)}}}\';;\n'
        "    esac;;\n"
        f'  inspect) printf \'{{"Digest":"{STUB_DIGEST}"}}\';;\n'
        "  *) exit 1;;\n"
        "esac\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)


def _stub_env(tmp_path: Path) -> dict[str, str]:
    _write_stub_skopeo(tmp_path)
    return {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
    }


def _write_lagged_data(tmp_path: Path) -> Path:
    """Allow-list that dead-ends at 0.4 while the registry has 0.4.1."""
    data = {
        "trusted_tasks": {
            "oci://quay.io/konflux-ci/tekton-catalog/task-lagged:0.4": [
                {"ref": OLD_DIGEST}
            ]
        }
    }
    path = tmp_path / "lagged-trusted.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _write_pin_yaml(tmp_path: Path, ref: str) -> Path:
    yaml_path = tmp_path / "pin.yaml"
    yaml_path.write_text(
        "spec:\n tasks:\n - taskRef:\n params:\n"
        " - name: bundle\n"
        f"          value: {ref}\n",
        encoding="utf-8",
    )
    return yaml_path


def test_script_exists() -> None:
    assert SCRIPT.is_file()


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_prints_usage_and_exits_zero(flag: str) -> None:
    result = _run(flag)
    assert result.returncode == 0
    assert "Usage:" in result.stdout


def test_unknown_option_exits_two() -> None:
    result = _run("--not-a-real-flag")
    assert result.returncode == 2
    assert "Unknown option" in result.stderr


def test_classifies_fixture_statuses() -> None:
    result = _run(
        "--no-registry",
        "--data-file",
        str(FIXTURES / "trusted.json"),
        "--now",
        NOW,
        "--horizon-days",
        "14",
        "--json",
        str(FIXTURES / "pipeline.yaml"),
    )
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    by_task = {row["task"]: row["status"] for row in payload["results"]}
    assert by_task["task-good"] == "trusted"
    assert by_task["task-successor"] == "expired"
    assert by_task["task-expiring"] == "expiring-no-successor"
    assert by_task["task-dead"] == "expired-no-successor"
    assert by_task["task-missing"] == "untrusted"
    assert "Slack #konflux-users" in result.stderr
    assert "expires on 2026-09-05T00:00:00Z" in result.stderr
    assert "horizon is 14 days" in result.stderr


def test_expiring_no_successor_exits_zero_when_alone(tmp_path: Path) -> None:
    yaml_path = tmp_path / "only-expiring.yaml"
    yaml_path.write_text(
        "spec:\n  tasks:\n  - taskRef:\n      params:\n"
        "      - name: bundle\n"
        "        value: quay.io/konflux-ci/tekton-catalog/task-expiring:0.1"
        "@sha256:dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd\n"
    )
    result = _run(
        "--no-registry",
        "--data-file",
        str(FIXTURES / "trusted.json"),
        "--now",
        NOW,
        "--horizon-days",
        "14",
        "--json",
        str(yaml_path),
    )
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["results"][0]["status"] == "expiring-no-successor"
    assert "ask in Slack #konflux-users" in result.stderr


def test_apply_rewrites_same_tag_digest_only(tmp_path: Path) -> None:
    dest = tmp_path / "pipeline.yaml"
    dest.write_text((FIXTURES / "pipeline.yaml").read_text())
    result = _run(
        "--no-registry",
        "--data-file",
        str(FIXTURES / "trusted.json"),
        "--now",
        NOW,
        "--horizon-days",
        "14",
        "--apply-trusted-digests",
        str(dest),
    )
    assert result.returncode == 1
    text = dest.read_text()
    assert (
        "task-successor:0.2@sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
        in text
    )
    assert (
        "task-successor:0.2@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        not in text
    )
    assert (
        "task-missing:0.2@sha256:1111111111111111111111111111111111111111111111111111111111111111"
        in text
    )


def test_print_digest_picks_usable_with_buffer() -> None:
    result = _run(
        "--no-registry",
        "--data-file",
        str(FIXTURES / "trusted.json"),
        "--now",
        NOW,
        "--horizon-days",
        "14",
        "--print-digest",
        "quay.io/konflux-ci/tekton-catalog/task-successor:0.2",
    )
    assert result.returncode == 0
    assert result.stdout.strip() == (
        "sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
    )


def test_print_latest_tag_falls_forward_to_registry_patch(tmp_path: Path) -> None:
    """Data dead-ends at 0.4 but the live registry has 0.4.1."""
    data_path = _write_lagged_data(tmp_path)
    env = _stub_env(tmp_path)
    result = _run_env(
        env,
        "--data-file",
        str(data_path),
        "--now",
        NOW,
        "--horizon-days",
        "14",
        "--print-latest-tag",
        "quay.io/konflux-ci/tekton-catalog/task-lagged",
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "0.4.1"
    assert "not listed yet" in result.stderr


def test_unlisted_current_pin_exits_zero_with_warning(tmp_path: Path) -> None:
    """A pin that already matches the live latest patch is only a warning."""
    data_path = _write_lagged_data(tmp_path)
    pin = _write_pin_yaml(
        tmp_path,
        f"quay.io/konflux-ci/tekton-catalog/task-lagged:0.4.1@{STUB_DIGEST}",
    )
    env = _stub_env(tmp_path)
    result = _run_env(
        env,
        "--data-file",
        str(data_path),
        "--now",
        NOW,
        "--horizon-days",
        "14",
        "--json",
        str(pin),
    )
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["results"][0]["status"] == "unlisted-current"
    assert "not yet in data-acceptable-bundles" in result.stderr


def test_registry_fallback_suggests_newer_patch_tag(tmp_path: Path) -> None:
    """An unknown pin gets a concrete registry-based successor suggestion."""
    data_path = _write_lagged_data(tmp_path)
    pin = _write_pin_yaml(
        tmp_path,
        f"quay.io/konflux-ci/tekton-catalog/task-regnew:0.5@{OLD_DIGEST}",
    )
    env = _stub_env(tmp_path)
    result = _run_env(
        env,
        "--data-file",
        str(data_path),
        "--now",
        NOW,
        "--horizon-days",
        "14",
        "--json",
        str(pin),
    )
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    row = payload["results"][0]
    assert row["status"] == "untrusted"
    assert row["suggested"] == (
        f"quay.io/konflux-ci/tekton-catalog/task-regnew:0.5.1@{STUB_DIGEST}"
    )


def _extract_bash_function(script: Path, name: str) -> str:
    """Return the named top-level `name() { ... }` body from a Bash script."""
    text = script.read_text(encoding="utf-8")
    marker = f"{name}() {{"
    start = text.find(marker)
    if start < 0:
        raise AssertionError(f"{name}() not found in {script}")
    depth = 0
    for index, char in enumerate(text[start:], start):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    raise AssertionError(f"{name}() is unclosed in {script}")


class TestIsNewerVersion:
    """sort -V based candidate comparison used by the bump check."""

    @staticmethod
    def _newer(current: str, candidate: str) -> int:
        function = _extract_bash_function(SCRIPT, "is_newer_version")
        result = subprocess.run(
            ["bash", "-c", f'{function}\nis_newer_version "{current}" "{candidate}"'],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode

    def test_candidate_newer(self) -> None:
        assert self._newer("0.1", "0.2") == 0

    def test_candidate_older(self) -> None:
        assert self._newer("0.2", "0.1") == 1

    def test_equal_is_not_newer(self) -> None:
        assert self._newer("0.1", "0.1") == 1

    def test_multicomponent(self) -> None:
        assert self._newer("1.9.7", "1.10.0") == 0
        assert self._newer("1.10.0", "1.9.7") == 1
