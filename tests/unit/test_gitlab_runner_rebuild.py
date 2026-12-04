"""Tests for the rhdh-base-images GitLab runner rebuild wrapper.

The implementation moved to the rhdh repo as build/ci/refresh-runner-image.sh
(RHIDP-19863); rebuildGitlabRunner.sh is a thin wrapper that clones
rhidp/rhdh at the stream branch over SSH and execs that script. These tests
exercise the wrapper interface offline: `git` is mocked so a "clone" produces
a fake rhdh checkout whose refresh-runner-image.sh stub records its argv.
Behavioral coverage of the repo script itself lives with the weekly CI job
that runs it (the public rhdh-skills CI cannot clone the internal repo).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = PROJECT_ROOT / "skills" / "ci" / "rhdh-base-images"
RUNNER_SCRIPT = SKILL_DIR / "scripts" / "rebuildGitlabRunner.sh"

GIT_MOCK = """#!/usr/bin/env bash
if [[ "$1" == "clone" ]]; then
  echo clone >> "$GITLOG"
  dir="${@: -1}"
  [[ -n "$dir" ]] || exit 1
  mkdir -p "$dir/build/ci" "$dir/.git"
  cat > "$dir/build/ci/refresh-runner-image.sh" <<'STUB'
#!/usr/bin/env bash
printf '%s\\n' "$0 $*" >> "$RECORD"
STUB
  exit 0
fi
echo "$*" >> "$GITLOG"
exit 0
"""


def _shell_script_cmd(script: Path, *args: str) -> list[str]:
    """Build argv to run a .sh script (via bash on Windows)."""
    if os.name == "nt":
        wsl = shutil.which("wsl")
        if wsl is None:
            pytest.skip("WSL bash required to run .sh scripts on Windows")
        converted_script = subprocess.run(
            [wsl, "wslpath", "-u", script.as_posix()],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        return [wsl, "bash", converted_script, *args]
    return [str(script), *args]


class _Env:
    """A mocked git on PATH plus an isolated XDG_CACHE_HOME."""

    def __init__(self, tmp_path: Path) -> None:
        self.cache = tmp_path / "cache"
        self.cache.mkdir()
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.clone_dir = self.cache / "rhdh-runner-refresh" / "rhdh"
        self.record = tmp_path / "argv.txt"
        self.gitlog = tmp_path / "gitlog.txt"
        (self.bin / "git").write_text(GIT_MOCK)
        (self.bin / "git").chmod(0o755)

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "XDG_CACHE_HOME": str(self.cache),
            "RECORD": str(self.record),
            "GITLOG": str(self.gitlog),
        }
        return subprocess.run(
            _shell_script_cmd(RUNNER_SCRIPT, *args),
            capture_output=True,
            text=True,
            env=env,
        )

    def stub_argv(self) -> str:
        return self.record.read_text().strip() if self.record.exists() else ""


class TestRebuildGitlabRunnerWrapper:
    """Interface tests for the wrapper."""

    def test_script_exists(self) -> None:
        assert RUNNER_SCRIPT.is_file()

    @pytest.mark.parametrize("flag", ["--help", "-h"])
    def test_help_prints_usage_and_exits_zero(self, flag: str, tmp_path: Path) -> None:
        result = _Env(tmp_path).run(flag)
        assert result.returncode == 0
        assert "Usage:" in result.stdout

    def test_unknown_option_exits_nonzero(self, tmp_path: Path) -> None:
        result = _Env(tmp_path).run("--nope")
        assert result.returncode != 0
        assert "unknown parameter" in result.stdout + result.stderr

    @pytest.mark.parametrize(
        "flag", ["--rhdh", "--version", "--builder-repo", "--expires", "--no-open"]
    )
    def test_removed_flags_fail_with_pointer(self, flag: str, tmp_path: Path) -> None:
        result = _Env(tmp_path).run("-b", "main", flag)
        assert result.returncode != 0
        assert "was removed" in result.stdout + result.stderr

    def test_missing_branch_exits_nonzero(self, tmp_path: Path) -> None:
        result = _Env(tmp_path).run("--push")
        assert result.returncode != 0
        assert "-b" in result.stdout + result.stderr
        assert "is required" in result.stdout + result.stderr

    def test_execs_repo_script_from_fresh_clone(self, tmp_path: Path) -> None:
        env = _Env(tmp_path)
        result = env.run("-b", "main", "--dry-run")
        assert result.returncode == 0
        assert env.clone_dir.is_dir()
        argv = env.stub_argv()
        assert argv.startswith(str(env.clone_dir))
        assert argv.endswith("-b main --dry-run")

    def test_push_and_builder_tag_pass_through(self, tmp_path: Path) -> None:
        env = _Env(tmp_path)
        result = env.run("-b", "release-2.1", "--builder-tag", "2.1-12", "--push")
        assert result.returncode == 0
        assert env.stub_argv().endswith("-b release-2.1 --builder-tag 2.1-12 --push")

    def test_value_flag_without_value_fails(self, tmp_path: Path) -> None:
        result = _Env(tmp_path).run("-b", "main", "--builder-tag")
        assert result.returncode != 0
        assert "needs a value" in result.stdout + result.stderr

    def test_cached_clone_is_reused_without_cloning(self, tmp_path: Path) -> None:
        env = _Env(tmp_path)
        assert env.run("-b", "main").returncode == 0
        env.record.unlink()
        assert env.run("-b", "main").returncode == 0
        assert env.gitlog.read_text().splitlines().count("clone") == 1
        assert "fetch" in env.gitlog.read_text()
        assert env.stub_argv().startswith(str(env.clone_dir))

    def test_missing_repo_script_in_clone_fails_loudly(self, tmp_path: Path) -> None:
        env = _Env(tmp_path)
        assert env.run("-b", "main").returncode == 0
        (env.clone_dir / "build" / "ci" / "refresh-runner-image.sh").unlink()
        result = env.run("-b", "main")
        assert result.returncode != 0
        assert "not found" in result.stdout + result.stderr
