"""Tests for cve-pr-review lockfile-diff-summary.sh semver comparison."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = (
    PROJECT_ROOT / "skills" / "security" / "cve-pr-review" / "scripts" / "lockfile-diff-summary.sh"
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


def _semver_lt(a: str, b: str) -> int:
    function = _extract_bash_function(SCRIPT, "semver_lt")
    result = subprocess.run(
        ["bash", "-c", f'{function}\nsemver_lt "{a}" "{b}"'],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("1.2.3", "1.2.4"),
        ("1.2", "1.10"),
        ("0.9.1", "0.9.2"),
        ("2.0.0", "10.0.0"),
    ],
)
def test_lt(a: str, b: str) -> None:
    assert _semver_lt(a, b) == 0


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("1.2.4", "1.2.3"),
        ("1.10", "1.2"),
        ("1.2.3", "1.2.3"),
        ("10.0.0", "2.0.0"),
    ],
)
def test_not_lt(a: str, b: str) -> None:
    assert _semver_lt(a, b) == 1


def test_leading_zeros_are_decimal_not_octal() -> None:
    # 09 must compare as nine, never as an invalid octal literal.
    assert _semver_lt("1.09.0", "1.10.0") == 0
    assert _semver_lt("1.10.0", "1.09.0") == 1
    assert _semver_lt("0.09", "0.10") == 0
