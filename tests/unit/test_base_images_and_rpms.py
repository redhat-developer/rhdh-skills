"""Tests for the rhdh-base-images shell interfaces."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import git_env

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = PROJECT_ROOT / "skills" / "ci" / "rhdh-base-images"
ANALYZE_SCRIPT = SKILL_DIR / "scripts" / "analyze-base-images.sh"
MAIN_SCRIPT = SKILL_DIR / "scripts" / "base-images-and-rpms.sh"

RHDH_ENV_VARS = ("RHDH_BUILD_SCRIPTS", "RHDH_REPO", "RHDH_OPERATOR_REPO")


def _clean_rhdh_env() -> dict[str, str]:
    """Return a copy of os.environ without base-images path overrides."""
    return {k: v for k, v in os.environ.items() if k not in RHDH_ENV_VARS}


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
        converted_args = []
        for arg in args:
            if len(arg) >= 3 and arg[1:3] == ":\\":
                arg = subprocess.run(
                    [wsl, "wslpath", "-u", arg.replace("\\", "/")],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.strip()
            converted_args.append(arg)
        return [wsl, "bash", converted_script, *converted_args]
    return [str(script), *args]


def _run_analyze(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    run_env = _clean_rhdh_env()
    if env:
        run_env.update(env)
    return subprocess.run(
        _shell_script_cmd(ANALYZE_SCRIPT, *args),
        capture_output=True,
        text=True,
        env=run_env,
    )


class TestAnalyzeBaseImagesScript:
    """Smoke tests for the bundled Bash analyzer."""

    def test_script_exists(self) -> None:
        assert ANALYZE_SCRIPT.is_file()

    @pytest.mark.parametrize("flag", ["--help", "-h"])
    def test_help_prints_usage_and_exits_zero(self, flag: str) -> None:
        result = _run_analyze(flag)
        assert result.returncode == 0
        assert "Usage:" in result.stdout + result.stderr

    def test_unknown_option_exits_nonzero(self) -> None:
        result = _run_analyze("--not-a-real-flag")
        assert result.returncode != 0
        assert "Unknown option" in result.stderr

    def test_missing_workdirs_without_env_exits_nonzero(self) -> None:
        result = _run_analyze()
        assert result.returncode != 0
        assert "Set RHDH_REPO and RHDH_OPERATOR_REPO" in result.stderr

    def test_missing_build_scripts_dir_exits_nonzero(self, tmp_path: Path) -> None:
        result = _run_analyze(
            "-w",
            str(tmp_path),
            env={
                "RHDH_REPO": str(tmp_path / "rhdh"),
                "RHDH_OPERATOR_REPO": str(tmp_path / "operator"),
            },
        )
        assert result.returncode != 0
        assert "Set RHDH_BUILD_SCRIPTS" in result.stderr

    @pytest.mark.skipif(shutil.which("skopeo") is None, reason="skopeo not installed")
    def test_missing_get_latest_script_exits_nonzero(self, tmp_path: Path) -> None:
        scripts_dir = tmp_path / "scripts"
        scripts_dir.mkdir()
        repo_dir = tmp_path / "repo"
        repo_dir.mkdir()

        result = _run_analyze(
            "-s",
            str(scripts_dir),
            "-w",
            str(repo_dir),
            env=_clean_rhdh_env(),
        )
        assert result.returncode != 0
        assert "getLatestImageTags.sh not found" in result.stderr

    @pytest.mark.skipif(shutil.which("skopeo") is None, reason="skopeo not installed")
    def test_missing_repo_dir_exits_nonzero(self, tmp_path: Path) -> None:
        scripts_dir = tmp_path / "scripts"
        scripts_dir.mkdir()
        (scripts_dir / "getLatestImageTags.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
        (scripts_dir / "getLatestImageTags.sh").chmod(0o755)

        result = _run_analyze(
            "-s",
            str(scripts_dir),
            "-w",
            str(tmp_path / "missing-repo"),
            env=_clean_rhdh_env(),
        )
        assert result.returncode != 0
        assert "Repo not found" in result.stderr

    @pytest.mark.skipif(shutil.which("skopeo") is None, reason="skopeo not installed")
    def test_no_containerfiles_found_exits_nonzero(self, tmp_path: Path) -> None:
        scripts_dir = tmp_path / "scripts"
        scripts_dir.mkdir()
        (scripts_dir / "getLatestImageTags.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
        (scripts_dir / "getLatestImageTags.sh").chmod(0o755)
        repo_dir = tmp_path / "empty-repo"
        repo_dir.mkdir()

        result = _run_analyze(
            "-s",
            str(scripts_dir),
            "-w",
            str(repo_dir),
            env=_clean_rhdh_env(),
        )
        assert result.returncode != 0
        assert "No Containerfiles or Dockerfiles found" in result.stdout + result.stderr

    @staticmethod
    def _setup_mock_glit(scripts_dir: Path, output: str) -> None:
        glit = scripts_dir / "getLatestImageTags.sh"
        glit.write_text(
            f"#!/usr/bin/env bash\ncat <<'EOF'\n{output.rstrip()}\nEOF\n",
        )
        glit.chmod(0o755)

    @staticmethod
    def _write_containerfile(repo_dir: Path, tag: str) -> Path:
        cf = repo_dir / "Containerfile"
        cf.write_text(
            "# https://registry.access.redhat.com/ubi9/nodejs-24\n"
            f"FROM registry.access.redhat.com/ubi9/nodejs-24:{tag}@sha256:abc AS skeleton\n"
        )
        return cf

    @pytest.mark.skipif(shutil.which("skopeo") is None, reason="skopeo not installed")
    def test_well_formed_latest_tag_selected(self, tmp_path: Path) -> None:
        scripts_dir = tmp_path / "scripts"
        scripts_dir.mkdir()
        self._setup_mock_glit(
            scripts_dir,
            "registry.access.redhat.com/ubi9/nodejs-24:1780432632\n"
            "registry.access.redhat.com/ubi9/nodejs-24:9.8-1780434037",
        )
        repo_dir = tmp_path / "repo"
        repo_dir.mkdir()
        self._write_containerfile(repo_dir, "9.8-1780430000")

        result = _run_analyze(
            "-s",
            str(scripts_dir),
            "-w",
            str(repo_dir),
            str(repo_dir / "Containerfile"),
            env=_clean_rhdh_env(),
        )
        assert result.returncode == 0
        assert "latest:  9.8-1780434037" in result.stdout
        assert "UPDATE AVAILABLE" in result.stdout

    @pytest.mark.skipif(shutil.which("skopeo") is None, reason="skopeo not installed")
    def test_bare_numeric_current_tag_warns_and_skips(self, tmp_path: Path) -> None:
        scripts_dir = tmp_path / "scripts"
        scripts_dir.mkdir()
        self._setup_mock_glit(
            scripts_dir,
            "registry.access.redhat.com/ubi9/nodejs-24:9.8-1780434037",
        )
        repo_dir = tmp_path / "repo"
        repo_dir.mkdir()
        self._write_containerfile(repo_dir, "1780432632")

        result = _run_analyze(
            "-s",
            str(scripts_dir),
            "-w",
            str(repo_dir),
            str(repo_dir / "Containerfile"),
            env=_clean_rhdh_env(),
        )
        assert result.returncode == 0
        assert "warning: current tag is not well-formed" in result.stdout
        assert "SKIPPED (malformed current tag" in result.stdout

    @pytest.mark.skipif(shutil.which("skopeo") is None, reason="skopeo not installed")
    def test_no_well_formed_latest_skips_update(self, tmp_path: Path) -> None:
        scripts_dir = tmp_path / "scripts"
        scripts_dir.mkdir()
        self._setup_mock_glit(
            scripts_dir,
            "registry.access.redhat.com/ubi9/nodejs-24:1780432632\n"
            "registry.access.redhat.com/ubi9/nodejs-24:1780439999",
        )
        repo_dir = tmp_path / "repo"
        repo_dir.mkdir()
        self._write_containerfile(repo_dir, "9.8-1780430000")

        result = _run_analyze(
            "-s",
            str(scripts_dir),
            "-w",
            str(repo_dir),
            str(repo_dir / "Containerfile"),
            env=_clean_rhdh_env(),
        )
        assert result.returncode == 0
        assert "no well-formed x.y-z or x.y.z-z tag" in result.stdout
        assert "SKIPPED (no well-formed tag" in result.stdout


NO_SOURCES_FOUND_FOR = "No sources found for"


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


class TestBaseImagesAndRpmsScript:
    """Smoke tests for the orchestrator --analyze flag."""

    def test_main_script_help_lists_analyze(self) -> None:
        result = subprocess.run(
            _shell_script_cmd(MAIN_SCRIPT, "--help"),
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0
        assert "--analyze" in result.stdout

    def test_skill_instructs_ignoring_rpm_source_warnings(self) -> None:
        skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        assert NO_SOURCES_FOUND_FOR in skill
        assert "no matching sources" in skill
        assert "Do not report them as unread, failed, or remaining" in skill

    def test_script_pipes_rpm_stderr_through_source_warning_filter(self) -> None:
        script = MAIN_SCRIPT.read_text(encoding="utf-8")
        assert 'filter_rpm_lockfile_source_warnings <"${rpm_err}"' in script

    def test_pip_install_suppresses_stdout(self) -> None:
        """pip stdout must not leak into the captured RPM_TOOL variable (RHIDP-18915)."""
        script = MAIN_SCRIPT.read_text(encoding="utf-8")
        assert "rpm-lockfile-prototype/archive/refs/heads/main.zip >/dev/null 2>&1" in script

    def test_rpm_lockfile_failure_reason_keeps_last_error_line(self) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "rpm_lockfile_failure_reason")
        traceback = (
            '  File "/rpm_lockfile/containers.py", line 49, in _copy_image\n'
            "    utils.logged_run(cmd, check=True)\n"
            "subprocess.CalledProcessError: Command '['skopeo', '--override-arch=arm64', 'copy', "
            "'docker://registry.access.redhat.com/ubi10/nodejs-24-minimal@sha256:af0b']' "
            "returned non-zero exit status 1.\n"
        )
        result = subprocess.run(
            ["bash", "-c", f"{function}\nrpm_lockfile_failure_reason"],
            input=traceback,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.startswith("subprocess.CalledProcessError: Command")
        assert "exit status 1" in result.stdout
        assert "\n" not in result.stdout.rstrip("\n")

    def test_rpm_lockfile_failure_reason_empty_on_blank_stderr(self) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "rpm_lockfile_failure_reason")
        result = subprocess.run(
            ["bash", "-c", f"{function}\nrpm_lockfile_failure_reason"],
            input="\n  \n",
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""

    def test_node_version_from_image_fails_when_extraction_fails(self, tmp_path: Path) -> None:
        """A failed image extraction returns nonzero; callers warn (RHIDP-18915)."""
        function = _extract_bash_function(MAIN_SCRIPT, "node_version_from_image")
        result = subprocess.run(
            [
                "bash",
                "-c",
                "image_extract_paths() { return 1; }\n"
                f"{function}\n"
                "node_version_from_image registry.example.com/ubi10/nodejs-24:10.3",
            ],
            capture_output=True,
            text=True,
            check=False,
            env=_clean_rhdh_env(),
        )
        assert result.returncode == 1
        assert result.stdout == ""

    def test_node_version_from_image_returns_version(self, tmp_path: Path) -> None:
        """The version is grepped from the image's node binaries."""
        function = _extract_bash_function(MAIN_SCRIPT, "node_version_from_image")
        result = subprocess.run(
            [
                "bash",
                "-c",
                "image_extract_paths() {\n"
                "  d=$(mktemp -d)\n"
                '  mkdir -p "$d/usr/bin" "$d/usr/lib64"\n'
                "  printf 'node-v24.22.3\\n' > \"$d/usr/bin/node24\"\n"
                "  printf 'libnode.so node-v24.22.3\\n' > \"$d/usr/lib64/libnode.so.124\"\n"
                '  echo "$d"\n'
                "}\n"
                f"{function}\n"
                "node_version_from_image registry.example.com/ubi10/nodejs-24:10.3",
            ],
            capture_output=True,
            text=True,
            check=False,
            env=_clean_rhdh_env(),
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == "v24.22.3\n"

    def test_update_nvm_releases_readme_rewrites_example_image_tags(self, tmp_path: Path) -> None:
        """README example podman run tags must follow the pinned builder FROM (RHIDP-18915)."""
        function = _extract_bash_function(MAIN_SCRIPT, "update_nvm_releases_readme")
        readme = tmp_path / "README.adoc"
        readme.write_text(
            "```\n"
            "podman run -it --rm --entrypoint /bin/bash --user root "
            "registry.access.redhat.com/ubi10/nodejs-24:10.2-1794203173 "
            '-c "node --version"\n'  # noqa: E501
            "v24.21.0\n"
            "```\n"
            "```\n"
            "NODE_HEADERS_VERSION=$(podman run -it --rm "
            "--entrypoint /bin/bash --user root "
            "registry.access.redhat.com/ubi10/nodejs-24:10.2-1794203173 "
            '-c "node --version" | tr -d "\\n\\r")\n'  # noqa: E501
            "NODE_HEADERS_VERSION=v24.21.0\n"
            "```\n"
            "As of 2026/10/01, this version is `v24.21.0`\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                f"cd {tmp_path} && {function}\n"
                "update_nvm_releases_readme README.adoc v24.22.3 "
                "registry.access.redhat.com/ubi10/nodejs-24:10.3-1796170904"
                "@sha256:e350838f5a1d54d13a62bea13c1b0728b6ccb1a6d0fff2d8fcd588cd7a143691",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        updated = readme.read_text(encoding="utf-8")
        assert "10.2-1794203173" not in updated
        assert updated.count("registry.access.redhat.com/ubi10/nodejs-24:10.3-1796170904") == 2
        # digest is stripped: the README examples carry tag-only refs
        assert "@sha256" not in updated
        assert "v24.22.3" in updated
        # the dated legacy line migrates to the dateless form
        assert "As of the last commit, this version is `v24.22.3`" in updated
        assert "2026/10/01" not in updated

    def test_update_nvm_releases_readme_is_idempotent(self, tmp_path: Path) -> None:
        """A dateless README with the current version rewrites to no diff (!1070)."""
        function = _extract_bash_function(MAIN_SCRIPT, "update_nvm_releases_readme")
        readme = tmp_path / "README.adoc"
        original = (
            "As of the last commit, this version is `v24.22.3`\nThe latest RPM is `v24.22.3`.\n"
        )
        readme.write_text(original, encoding="utf-8")
        result = subprocess.run(
            [
                "bash",
                "-c",
                f"cd {tmp_path} && {function}\nupdate_nvm_releases_readme README.adoc v24.22.3",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert readme.read_text(encoding="utf-8") == original

    def test_update_nvm_releases_readme_without_image_keeps_tags(self, tmp_path: Path) -> None:
        """No image passed (legacy callers): example tags stay untouched."""
        function = _extract_bash_function(MAIN_SCRIPT, "update_nvm_releases_readme")
        readme = tmp_path / "README.adoc"
        readme.write_text(
            'podman run registry.access.redhat.com/ubi9/nodejs-22:9.6-123 -c "node --version"\n'
            "As of 2026/10/01, this version is `v22.5.0`\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                f"cd {tmp_path} && {function}\nupdate_nvm_releases_readme README.adoc v22.6.0",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        updated = readme.read_text(encoding="utf-8")
        assert "ubi9/nodejs-22:9.6-123" in updated
        assert "v22.6.0" in updated
        assert "As of the last commit, this version is `v22.6.0`" in updated

    def test_nvm_readme_documents_image_detects_stale_tag(self, tmp_path: Path) -> None:
        """A README pinned to an old UBI tag is stale even when the node version matches."""
        version_fn = _extract_bash_function(MAIN_SCRIPT, "nvm_readme_documents_version")
        image_fn = _extract_bash_function(MAIN_SCRIPT, "nvm_readme_documents_image")
        readme = tmp_path / "README.adoc"
        readme.write_text(
            "podman run registry.access.redhat.com/ubi10/nodejs-24:10.2-1794203173\n"
            "As of 2026/12/02, this version is `v24.22.3`\n",
            encoding="utf-8",
        )
        image = "registry.access.redhat.com/ubi10/nodejs-24:10.3-1796170904@sha256:abc"
        for expected, ref in ((1, image), (0, "")):
            result = subprocess.run(
                [
                    "bash",
                    "-c",
                    f"cd {tmp_path} && {image_fn}\n"
                    f"nvm_readme_documents_image README.adoc '{ref}'; exit $?",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == expected, result.stderr
        # The dated legacy form is stale for the version check: it rewrites on
        # every run (!1070), so only the dateless line counts.
        result = subprocess.run(
            [
                "bash",
                "-c",
                f"cd {tmp_path} && {version_fn}\n"
                "nvm_readme_documents_version README.adoc v24.22.3; exit $?",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 1, result.stderr
        readme.write_text(
            "podman run registry.access.redhat.com/ubi10/nodejs-24:10.2-1794203173\n"
            "As of the last commit, this version is `v24.22.3`\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                f"cd {tmp_path} && {version_fn} && {image_fn}\n"
                "nvm_readme_documents_version README.adoc v24.22.3 "
                "&& nvm_readme_documents_image README.adoc "
                "registry.access.redhat.com/ubi10/nodejs-24:10.2-1794203173; exit $?",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr

    def test_filter_rpm_lockfile_source_warnings_drops_noise(self) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "filter_rpm_lockfile_source_warnings")
        noise = (
            f"WARNING:rpm_lockfile:{NO_SOURCES_FOUND_FOR} "
            "kernel-headers-5.14.0-687.41.1.el9_8.x86_64\n"
            f"WARNING:rpm_lockfile:{NO_SOURCES_FOUND_FOR} efi-srpm-macros-6-4.el9.noarch\n"
            "note: no matching sources for kernel-headers\n"
            "error: dnf transaction failed\n"
        )
        result = subprocess.run(
            ["bash", "-c", f"{function}\nfilter_rpm_lockfile_source_warnings"],
            input=noise,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == "error: dnf transaction failed\n"

    def test_latest_openshift_el9_beta_stream_from_listing_picks_highest(self) -> None:
        function = _extract_bash_function(
            MAIN_SCRIPT, "latest_openshift_el9_beta_stream_from_listing"
        )
        listing = (
            '<a href="4.19-el9-beta/">4.19-el9-beta/</a>\n'
            '<a href="4.21-el9-beta/">4.21-el9-beta/</a>\n'
            '<a href="4.22-el9-beta/">4.22-el9-beta/</a>\n'
            '<a href="4.9-el9-beta/">4.9-el9-beta/</a>\n'
        )
        result = subprocess.run(
            ["bash", "-c", f"{function}\nlatest_openshift_el9_beta_stream_from_listing"],
            input=listing,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "4.22-el9-beta"

    def test_bump_openshift_rpm_repos_in_file_rewrites_url_and_repoid(self, tmp_path: Path) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "bump_openshift_rpm_repos_in_file")
        rpms_in = tmp_path / "rpms.in.yaml"
        rpms_in.write_text(
            "    - repoid: rhocp-4.21-for-rhel-9-$basearch-rpms\n"
            "      baseurl: https://mirror.openshift.com/pub/openshift-v4/"
            "$basearch/dependencies/rpms/4.21-el9-beta/\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'{function}\nbump_openshift_rpm_repos_in_file "$1" "$2"',
                "bash",
                str(rpms_in),
                "4.22-el9-beta",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        text = rpms_in.read_text(encoding="utf-8")
        assert "4.22-el9-beta" in text
        assert "rhocp-4.22-for-rhel-9-$basearch-rpms" in text
        assert "4.21-el9-beta" not in text
        assert "rhocp-4.21-for-rhel-9-" not in text

    def test_bump_openshift_rpm_repos_in_file_noop_when_already_latest(
        self, tmp_path: Path
    ) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "bump_openshift_rpm_repos_in_file")
        original = (
            "    - repoid: rhocp-4.22-for-rhel-9-$basearch-rpms\n"
            "      baseurl: https://mirror.openshift.com/pub/openshift-v4/"
            "$basearch/dependencies/rpms/4.22-el9-beta/\n"
        )
        rpms_in = tmp_path / "rpms.in.yaml"
        rpms_in.write_text(original, encoding="utf-8")
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'{function}\nbump_openshift_rpm_repos_in_file "$1" "$2"',
                "bash",
                str(rpms_in),
                "4.22-el9-beta",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert rpms_in.read_text(encoding="utf-8") == original

    def test_released_openshift_4y_versions_from_json_keeps_plain_4y(self) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "released_openshift_4y_versions_from_json")
        payload = (
            '{"data":[{"versions":['
            '{"name":"4.22"},{"name":"4.21"},{"name":"4.6 EUS"},{"name":"3"}'
            "]}]}"
        )
        result = subprocess.run(
            ["bash", "-c", f"{function}\nreleased_openshift_4y_versions_from_json"],
            input=payload,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.split() == ["4.21", "4.22"]

    def test_released_el9_beta_stream_ignores_unreleased_directories(self) -> None:
        function = _extract_bash_function(
            MAIN_SCRIPT, "latest_released_openshift_el9_beta_stream_from_listing"
        )
        listing = (
            '<a href="4.22-el9-beta/">4.22-el9-beta/</a>\n'
            '<a href="4.23-el9-beta/">4.23-el9-beta/</a>\n'
            '<a href="5.1-el9-beta/">5.1-el9-beta/</a>\n'
        )
        released = "4.20\n4.21\n4.22\n"
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'{function}\nlatest_released_openshift_el9_beta_stream_from_listing "$1"',
                "bash",
                released,
            ],
            input=listing,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "4.22-el9-beta"

    def test_released_el9_beta_stream_empty_when_only_unreleased(self) -> None:
        function = _extract_bash_function(
            MAIN_SCRIPT, "latest_released_openshift_el9_beta_stream_from_listing"
        )
        listing = '<a href="5.1-el9-beta/">5.1-el9-beta/</a>\n'
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'{function}\nlatest_released_openshift_el9_beta_stream_from_listing "$1"',
                "bash",
                "4.22\n",
            ],
            input=listing,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == ""

    def test_bump_rhocp_version_in_file_rewrites_rhocp_only(self, tmp_path: Path) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "bump_rhocp_version_in_file")
        containerfile = tmp_path / "builder.Containerfile"
        containerfile.write_text(
            "dnf config-manager --add-repo "
            "https://rhsm-pulp.corp.redhat.com/content/dist/layered/rhel10/"
            "x86_64/ocp-tools/4.22/os/ -q\n"
            "dnf config-manager --add-repo "
            "https://rhsm-pulp.corp.redhat.com/content/dist/layered/rhel10/"
            "x86_64/rhocp/4.21/os/ -q\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'{function}\nbump_rhocp_version_in_file "$1" "$2"',
                "bash",
                str(containerfile),
                "4.22",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        text = containerfile.read_text(encoding="utf-8")
        assert "/rhocp/4.22/os/" in text
        assert "/rhocp/4.21/" not in text
        assert "/ocp-tools/4.22/os/" in text

    def test_bump_catalog_builder_release_increments_suffix(self, tmp_path: Path) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "bump_catalog_builder_release")
        containerfile = tmp_path / "builder.Containerfile"
        containerfile.write_text(
            '      version="2.2" \\\n'
            '      release="3" \\\n'
            '      rhdh.version="2.2.0" \\\n'
            '      konflux.additional-tags="next, 2.2, 2.2.0, 2.2-3, '
            'node-v${NODE_VERSION}" \\\n',
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'{function}\nbump_catalog_builder_release "$1"',
                "bash",
                str(containerfile),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        text = containerfile.read_text(encoding="utf-8")
        assert 'version="2.2"' in text
        assert 'release="4"' in text
        assert 'rhdh.version="2.2.0"' in text
        assert 'konflux.additional-tags="next, 2.2, 2.2.0, 2.2-4, node-v${NODE_VERSION}"' in text

    def test_sync_catalog_builder_pipeline_base_image_sets_and_inserts(
        self, tmp_path: Path
    ) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "sync_catalog_builder_pipeline_base_image")
        tekton = tmp_path / ".tekton"
        tekton.mkdir()
        image = (
            "registry.access.redhat.com/ubi10/nodejs-24:10.2-1"
            "@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        )
        existing = tekton / "plugin-catalog-builder-2-push.yaml"
        existing.write_text(
            "    - name: build-source-image\n"
            "      params:\n"
            "      - name: BINARY_IMAGE\n"
            '        value: "quay.io/example:old"\n'
            "      - name: BASE_IMAGES\n"
            '        value: "registry.access.redhat.com/ubi10/nodejs-24:old"\n'
            "      runAfter:\n"
            "      - build-image-index\n",
            encoding="utf-8",
        )
        missing = tekton / "plugin-catalog-builder-2-1-push.yaml"
        missing.write_text(
            "    - name: build-source-image\n"
            "      params:\n"
            "      - name: BINARY_IMAGE\n"
            '        value: "quay.io/example:old"\n'
            "      runAfter:\n"
            "      - build-image-index\n",
            encoding="utf-8",
        )
        other = tekton / "plugin-catalog-index-2-push.yaml"
        other.write_text("name: build-source-image\n", encoding="utf-8")
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'{function}\nsync_catalog_builder_pipeline_base_image "$1" "$2"',
                "bash",
                str(tmp_path),
                image,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        updated = existing.read_text(encoding="utf-8")
        inserted = missing.read_text(encoding="utf-8")
        assert f'value: "{image}"' in updated
        assert "nodejs-24:old" not in updated
        assert f'name: BASE_IMAGES\n        value: "{image}"' in inserted
        assert inserted.index("BASE_IMAGES") < inserted.index("runAfter")
        assert other.read_text(encoding="utf-8") == "name: build-source-image\n"

    def test_rpm_lockfile_prototype_args_bare_for_installroot(self, tmp_path: Path) -> None:
        helpers = (
            _extract_bash_function(MAIN_SCRIPT, "containerfile_uses_installroot")
            + "\n"
            + _extract_bash_function(MAIN_SCRIPT, "rpm_lockfile_prototype_args")
        )
        dockerfile = tmp_path / "Dockerfile"
        dockerfile.write_text(
            "RUN dnf install --installroot /mnt/rootfs openssl --releasever 10 -y\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'{helpers}\nrpm_lockfile_prototype_args "$1" "$2"',
                "bash",
                str(dockerfile),
                "Dockerfile",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "--bare rpms.in.yaml"

    def test_rpm_lockfile_prototype_args_layered_uses_containerfile(self, tmp_path: Path) -> None:
        helpers = (
            _extract_bash_function(MAIN_SCRIPT, "containerfile_uses_installroot")
            + "\n"
            + _extract_bash_function(MAIN_SCRIPT, "rpm_lockfile_prototype_args")
        )
        containerfile = tmp_path / "Containerfile"
        containerfile.write_text(
            "RUN microdnf install -y tar gzip jq\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'{helpers}\nrpm_lockfile_prototype_args "$1" "$2"',
                "bash",
                str(containerfile),
                "Containerfile",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "-f Containerfile rpms.in.yaml"

    def test_skill_covers_openshift_el9_beta_rpm_bump(self) -> None:
        skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        assert "N-el9-beta" in skill
        assert "latest **released** 4.y stream" in skill
        assert "/rhocp/4.N/" in skill
        script = MAIN_SCRIPT.read_text(encoding="utf-8")
        assert "bump_openshift_rpm_repos" in script
        assert "bump_catalog_builder_rhocp" in script
        assert "rpm_lockfile_prototype_args" in script
        assert "--bare rpms.in.yaml" in script
        assert "keeping existing rpms.lock.yaml" in script
        assert "rpm-lockfile-prototype --bare" in skill
        unresolved = script.split(
            'catalog_node "plugin-catalog: could not resolve a Node headers version', 1
        )[1][:500]
        assert (
            'commit_catalog_builder_paths "${git_branch}" "chore: pin catalog builder"'
            in unresolved
        )
        assert (
            'commit_push_paths "${branch}" "chore: update rpms.lock.yaml [skip-build]" rpms.lock.yaml rpms.in.yaml'
            in script
        )

    def test_bot_identity_is_env_driven(self) -> None:
        """No hardcoded bot mailbox in the skill (SkillEvaluator PII check)."""
        script = MAIN_SCRIPT.read_text(encoding="utf-8")
        assert "rhdh-bot@redhat.com" not in script
        assert 'git config user.email "${RHDH_BOT_EMAIL}"' in script
        assert 'git config user.name "${RHDH_BOT_NAME}"' in script

    def test_skill_forbids_go_toolchain_downgrade(self) -> None:
        skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        assert "Never lower either to match an" in skill
        assert "older **image**" in skill
        script = MAIN_SCRIPT.read_text(encoding="utf-8")
        assert "will not downgrade" in script

    def test_skill_caps_toolchain_at_renovate_go_pin(self) -> None:
        """The toolchain never crosses the renovate go pin (RHIDP-18915)."""
        skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        assert "`constraints.go`" in skill
        assert "source of" in skill and "ceiling" in skill
        assert "docs/go-version-policy.md#tldr" in skill
        repos = (SKILL_DIR / "references" / "repos.md").read_text(encoding="utf-8")
        # repos.md owns facts + pointers; the rules live in the workflow.
        assert "rules in `references/update-base-images.md` → Go toolchain" in repos
        workflow = (SKILL_DIR / "references" / "update-base-images.md").read_text(encoding="utf-8")
        assert "Never bump `toolchain` across a Go minor" in workflow
        assert "Go line — the Renovate pin, respected on every branch" in workflow
        assert "docs/go-version-policy.md#tldr" in workflow
        script = MAIN_SCRIPT.read_text(encoding="utf-8")
        assert "go_version_same_minor " in script
        assert "$(go_mod_renovate_go_line)" in script
        # The gates must sit inside the bump decision, not beside it.
        decision = script.split("bump_toolchain=1", 1)[0]
        assert "go_version_same_minor" in decision
        assert "go_mod_renovate_go_line" in decision

    def test_skill_moves_renovate_pin_with_main_go_bumps(self) -> None:
        """A .y bump on main carries the renovate pin in the same commit."""
        skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        assert "pin in the same commit" in skill
        workflow = (SKILL_DIR / "references" / "update-base-images.md").read_text(encoding="utf-8")
        assert "updates the pin in the same commit" in workflow
        script = MAIN_SCRIPT.read_text(encoding="utf-8")
        assert "write_renovate_go_pin " in script
        assert "mod_paths+=(.github/renovate.json)" in script

    def test_skill_documents_release_exception_path(self) -> None:
        """An exception-raised release go line keeps receiving patch updates."""
        workflow = (SKILL_DIR / "references" / "update-base-images.md").read_text(encoding="utf-8")
        assert "when a security fix raises a release branch's go line (1.26 → 1.27.1" in workflow
        assert "later weekly runs then align `toolchain` to patch releases" in workflow

    def test_catalog_git_branch_for_maps_release_line(self) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "catalog_git_branch_for")
        cases = (
            ("main", "main"),
            ("release-1.10", "rhdh-1.10-rhel-9"),
            ("release-2.1", "release-2.1"),
        )
        for github_branch, catalog_branch in cases:
            result = subprocess.run(
                [
                    "bash",
                    "-c",
                    (
                        'die() { echo "$*" >&2; exit 1; }\n'
                        f"{function}\ncatalog_git_branch_for {github_branch}"
                    ),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == 0, result.stderr
            assert result.stdout.strip() == catalog_branch

    @pytest.mark.parametrize(
        ("branch", "marker", "expected"),
        [
            ("main", "cmd/gather", "rhdh-must-gather"),
            ("release-2.1", "cmd/gather", "rhdh-must-gather"),
            ("release-1.10", "collection-scripts", "rhdh-must-gather"),
            ("release-1.10", "cmd/gather", "unknown"),
            ("main", "collection-scripts", "unknown"),
        ],
    )
    def test_detect_repo_kind_must_gather_markers(
        self, tmp_path: Path, branch: str, marker: str, expected: str
    ) -> None:
        detect = _extract_bash_function(MAIN_SCRIPT, "detect_repo_kind")
        present = _extract_bash_function(MAIN_SCRIPT, "must_gather_marker_present")
        repo = tmp_path / "must-gather"
        (repo / marker).mkdir(parents=True)
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'{present}\n{detect}\nBRANCH={branch} detect_repo_kind "$1"',
                "bash",
                str(repo),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == expected

    @pytest.mark.parametrize("hook_environment", [False, True])
    def test_detect_repo_kind_must_gather_uses_target_branch_tree(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hook_environment: bool
    ) -> None:
        outer = tmp_path / "hook-repository"
        if hook_environment:
            subprocess.run(
                ["git", "init", "-b", "main", str(outer)],
                check=True,
                capture_output=True,
                env=git_env(),
            )
            monkeypatch.setenv("GIT_DIR", str(outer / ".git"))
            monkeypatch.setenv("GIT_WORK_TREE", str(outer))
            monkeypatch.setenv("GIT_INDEX_FILE", str(outer / ".git" / "index"))
        detect = _extract_bash_function(MAIN_SCRIPT, "detect_repo_kind")
        present = _extract_bash_function(MAIN_SCRIPT, "must_gather_marker_present")
        repo = tmp_path / "must-gather"
        repo.mkdir()
        git = ["git", "-C", str(repo), "-c", "user.email=test@example.com", "-c", "user.name=test"]
        # A commit hook exports repository-local Git variables. Do not let this
        # temporary repository's commands reach the checkout running the hook.
        env = git_env()
        subprocess.run([*git, "init", "-b", "main"], check=True, capture_output=True, env=env)
        (repo / "cmd" / "gather").mkdir(parents=True)
        (repo / "cmd" / "gather" / "keep").write_text("ok\n")
        subprocess.run([*git, "add", "cmd"], check=True, capture_output=True, env=env)
        subprocess.run([*git, "commit", "-m", "gather"], check=True, capture_output=True, env=env)
        subprocess.run([*git, "checkout", "-b", "other"], check=True, capture_output=True, env=env)
        subprocess.run([*git, "rm", "-r", "cmd"], check=True, capture_output=True, env=env)
        subprocess.run(
            [*git, "commit", "-m", "drop gather"], check=True, capture_output=True, env=env
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'{present}\n{detect}\nBRANCH=main detect_repo_kind "$1"',
                "bash",
                str(repo),
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "rhdh-must-gather"
        if hook_environment:
            outer_head = subprocess.run(
                ["git", "-C", str(outer), "rev-parse", "--verify", "HEAD"],
                check=False,
                capture_output=True,
                env=git_env(),
            )
            assert outer_head.returncode != 0, (
                "temporary-repository commands committed into the hook repository"
            )

    def test_detect_repo_kind_hub_lockfiles_are_not_must_gather(self, tmp_path: Path) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "detect_repo_kind")
        repo = tmp_path / "rhdh"
        repo.mkdir()
        (repo / "package.json").write_text("{}\n")
        (repo / "rpms.in.yaml").write_text("packages: []\n")
        (repo / "rpms.lock.yaml").write_text("lockfileVersion: 1\n")
        result = subprocess.run(
            ["bash", "-c", f'{function}\ndetect_repo_kind "$1"', "bash", str(repo)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "rhdh"

    def test_detect_repo_kind_operator_lockfiles_are_not_must_gather(self, tmp_path: Path) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "detect_repo_kind")
        repo = tmp_path / "operator"
        repo.mkdir()
        (repo / "Dockerfile").write_text("FROM registry.access.redhat.com/ubi9/ubi:latest\n")
        (repo / "go.mod").write_text(
            "module github.com/redhat-developer/rhdh-operator\n\ngo 1.24.0\n"
        )
        (repo / "rpms.in.yaml").write_text("packages: []\n")
        (repo / "rpms.lock.yaml").write_text("lockfileVersion: 1\n")
        result = subprocess.run(
            ["bash", "-c", f'{function}\ndetect_repo_kind "$1"', "bash", str(repo)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "rhdh-operator"

    def test_detect_repo_kind_plugin_catalog(self, tmp_path: Path) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "detect_repo_kind")
        repo = tmp_path / "catalog"
        (repo / "build" / "containerfiles").mkdir(parents=True)
        (repo / ".tekton").mkdir()
        (repo / "build" / "containerfiles" / "builder.Containerfile").write_text("FROM x\n")
        (repo / ".nvmrc").write_text("24.19.0\n")
        (repo / ".tekton" / "updatePLRs.sh").write_text("#!/bin/bash\n")
        result = subprocess.run(
            ["bash", "-c", f'{function}\ndetect_repo_kind "$1"', "bash", str(repo)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "rhdh-plugin-catalog"

    def test_detect_repo_kind_overlays(self, tmp_path: Path) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "detect_repo_kind")
        repo = tmp_path / "overlays"
        repo.mkdir()
        (repo / "workspaces").mkdir()
        (repo / "versions.json").write_text('{\n    "node": "24.14.0"\n}\n')
        result = subprocess.run(
            ["bash", "-c", f'{function}\ndetect_repo_kind "$1"', "bash", str(repo)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "rhdh-plugin-export-overlays"

    def test_skill_covers_catalog_and_overlays(self) -> None:
        skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        assert "plugin-catalog" in skill
        assert "versions.json" in skill
        repos = (SKILL_DIR / "references" / "repos.md").read_text(encoding="utf-8")
        assert "rhidp/rhdh-plugin-catalog" in repos
        assert "rhdh-plugin-export-overlays" in repos
        assert "Not this skill: rhdh-plugin-catalog" not in repos

    def test_nodejs_builder_image_accepts_ubi10(self, tmp_path: Path) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "rhdh_nodejs_builder_image")
        cf = tmp_path / "Containerfile"
        cf.write_text(
            "FROM registry.access.redhat.com/ubi10/nodejs-24:10.0-1@sha256:abc AS skeleton\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'{function}\nrhdh_nodejs_builder_image "$1"',
                "bash",
                str(cf),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert "ubi10/nodejs-24:10.0-1@sha256:abc" in result.stdout


class TestGoVersionGte:
    """Forward-only Go toolchain compares used before editing operator go.mod."""

    @staticmethod
    def _gte(left: str, right: str) -> int:
        function = _extract_bash_function(MAIN_SCRIPT, "go_version_gte")
        quoted_left = "''" if left == "" else left
        quoted_right = "''" if right == "" else right
        result = subprocess.run(
            ["bash", "-c", f"{function}\ngo_version_gte {quoted_left} {quoted_right}"],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode

    def test_newer_patch_is_gte(self) -> None:
        assert self._gte("1.26.6", "1.26.5") == 0

    def test_older_patch_is_not_gte(self) -> None:
        assert self._gte("1.26.5", "1.26.6") == 1

    def test_equal_is_gte(self) -> None:
        assert self._gte("1.26.5", "1.26.5") == 0

    def test_strips_go_prefix(self) -> None:
        assert self._gte("go1.26.6", "1.26.5") == 0

    def test_empty_is_not_gte(self) -> None:
        assert self._gte("", "1.26.5") == 1


class TestGoVersionSameMinor:
    """The toolchain never crosses the renovate go pin (RHIDP-18915)."""

    @staticmethod
    def _same_minor(left: str, right: str) -> int:
        helpers = (
            _extract_bash_function(MAIN_SCRIPT, "go_version_minor_line")
            + "\n"
            + _extract_bash_function(MAIN_SCRIPT, "go_version_same_minor")
        )
        quoted_left = "''" if left == "" else left
        quoted_right = "''" if right == "" else right
        result = subprocess.run(
            ["bash", "-c", f"{helpers}\ngo_version_same_minor {quoted_left} {quoted_right}"],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode

    def test_same_minor_patch_gap_shares_line(self) -> None:
        assert self._same_minor("go1.26.11", "1.26.0") == 0

    def test_equal_shares_line(self) -> None:
        assert self._same_minor("1.26.5", "1.26.5") == 0

    def test_renovate_pin_matches_patch_versions(self) -> None:
        assert self._same_minor("1.26", "go1.26.11") == 0

    def test_cross_minor_does_not_share_line(self) -> None:
        assert self._same_minor("go1.27.4", "1.26.0") == 1

    def test_renovate_pin_rejects_newer_minor(self) -> None:
        assert self._same_minor("1.26", "go1.27.4") == 1

    def test_major_gap_does_not_share_line(self) -> None:
        assert self._same_minor("2.0.0", "1.26.0") == 1

    def test_empty_never_shares_line(self) -> None:
        assert self._same_minor("", "1.26.0") == 1


class TestGoModRenovateGoLine:
    """The renovate constraints.go pin is the repo's declared go line."""

    @staticmethod
    def _go_line(tmp_path: Path, renovate_json: str) -> str:
        helpers = _extract_bash_function(MAIN_SCRIPT, "go_mod_renovate_go_line")
        (tmp_path / ".github").mkdir()
        (tmp_path / ".github" / "renovate.json").write_text(renovate_json, encoding="utf-8")
        result = subprocess.run(
            ["bash", "-c", f"cd {tmp_path} && {helpers}\ngo_mod_renovate_go_line"],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.stdout.strip()

    def test_reads_constraints_go(self, tmp_path: Path) -> None:
        assert self._go_line(tmp_path, '{"constraints": {"go": "1.26"}}') == "1.26"

    def test_empty_when_no_pin(self, tmp_path: Path) -> None:
        assert self._go_line(tmp_path, '{"constraints": {}}') == ""

    def test_empty_when_no_renovate_file(self, tmp_path: Path) -> None:
        result = subprocess.run(
            [
                "bash",
                "-c",
                (
                    _extract_bash_function(MAIN_SCRIPT, "go_mod_renovate_go_line")
                    + f"\ncd {tmp_path} && go_mod_renovate_go_line"
                ),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.stdout.strip() == ""


class TestWriteRenovateGoPin:
    """A main-branch go bump rewrites constraints.go, preserving the rest."""

    def test_rewrites_pin_and_keeps_other_keys(self, tmp_path: Path) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "write_renovate_go_pin")
        (tmp_path / ".github").mkdir()
        (tmp_path / ".github" / "renovate.json").write_text(
            '{"constraints": {"go": "1.26"}, "labels": ["kind/dependency upgrade"]}',
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                f"cd {tmp_path} && {function}\nwrite_renovate_go_pin 1.27",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        data = json.loads((tmp_path / ".github" / "renovate.json").read_text(encoding="utf-8"))
        assert data["constraints"]["go"] == "1.27"
        assert data["labels"] == ["kind/dependency upgrade"]


class TestGoModTidyContainerFree:
    """go mod tidy must work where no container can start (RHIDP-18915)."""

    IMAGE = "registry.access.redhat.com/ubi10/go-toolset:10.3-1796214065@sha256:8ebb0f0f"

    @staticmethod
    def _install_fake_skopeo(bin_dir: Path, layer_tar: Path, digest: str = "golayer") -> None:
        """A skopeo stub whose `copy ... dir:DEST` materializes a dir: layout."""
        skopeo = bin_dir / "skopeo"
        skopeo.write_text(
            "#!/usr/bin/env bash\n"
            'dest="${@: -1}"\n'
            '[[ "${dest}" == dir:* ]] || exit 1\n'
            'dest="${dest#dir:}"\n'
            'mkdir -p "${dest}"\n'
            'printf \'{"schemaVersion":2,"layers":[{"digest":"sha256:' + digest + "\"}]}\\n'"  # noqa: E501
            '  > "${dest}/manifest.json"\n'
            f"cp '{layer_tar}' \"${{dest}}/{digest}\"\n",
            encoding="utf-8",
        )
        skopeo.chmod(0o755)

    @staticmethod
    def _make_golang_layer(root: Path) -> Path:
        """Layer tarball carrying a stub /usr/lib/golang/bin/go."""
        goroot = root / "usr/lib/golang/bin"
        goroot.mkdir(parents=True)
        go_bin = goroot / "go"
        go_bin.write_text(
            '#!/usr/bin/env bash\necho "goroot=$GOROOT cwd=$(pwd) args=$*" > "$GO_MARKER"\n',
            encoding="utf-8",
        )
        go_bin.chmod(0o755)
        layer = root.parent / "layer.tar"
        subprocess.run(
            ["tar", "-cf", str(layer), "-C", str(root), "usr"],
            check=True,
        )
        return layer

    def test_go_toolchain_root_from_image_extracts_goroot(self, tmp_path: Path) -> None:
        function = (
            _extract_bash_function(MAIN_SCRIPT, "image_extract_paths")
            + "\n"
            + (_extract_bash_function(MAIN_SCRIPT, "go_toolchain_root_from_image"))
        )
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        layer = self._make_golang_layer(tmp_path / "layer-root")
        self._install_fake_skopeo(bin_dir, layer)
        result = subprocess.run(
            [
                "bash",
                "-c",
                f"{function}\ngo_toolchain_root_from_image '{self.IMAGE}'",
            ],
            capture_output=True,
            text=True,
            check=False,
            env={**_clean_rhdh_env(), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
        )
        assert result.returncode == 0, result.stderr
        extracted = Path(result.stdout.strip())
        assert os.access(extracted / "usr/lib/golang/bin/go", os.X_OK)

    def test_go_toolchain_root_from_image_rejects_image_without_golang(
        self, tmp_path: Path
    ) -> None:
        function = (
            _extract_bash_function(MAIN_SCRIPT, "image_extract_paths")
            + "\n"
            + (_extract_bash_function(MAIN_SCRIPT, "go_toolchain_root_from_image"))
        )
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        empty_layer = tmp_path / "layer.tar"
        empty_layer.write_bytes(b"")
        self._install_fake_skopeo(bin_dir, empty_layer)
        result = subprocess.run(
            [
                "bash",
                "-c",
                f"{function}\ngo_toolchain_root_from_image '{self.IMAGE}'",
            ],
            capture_output=True,
            text=True,
            check=False,
            env={**_clean_rhdh_env(), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
        )
        assert result.returncode == 1

    def test_go_mod_tidy_runs_native_extracted_go_first(self, tmp_path: Path) -> None:
        """The extracted toolset go runs natively, before any runtime fallback."""
        extract_fn = (
            _extract_bash_function(MAIN_SCRIPT, "image_extract_paths")
            + "\n"
            + (_extract_bash_function(MAIN_SCRIPT, "go_toolchain_root_from_image"))
        )
        tidy_fn = (
            _extract_bash_function(MAIN_SCRIPT, "go_mod_tidy")
            + "\n"
            + (_extract_bash_function(MAIN_SCRIPT, "go_mod_tidy_once"))
        )
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        layer = self._make_golang_layer(tmp_path / "layer-root")
        self._install_fake_skopeo(bin_dir, layer)
        repo = tmp_path / "repo"
        repo.mkdir()
        marker = tmp_path / "marker.txt"
        # PATH holds only the stub dir and the coreutils dirs the functions need
        # (mktemp, sed, jq, tar, grep) — deliberately no podman or docker.
        coreutils = f"{Path('/usr/bin').resolve()}{os.pathsep}{Path('/bin').resolve()}"
        result = subprocess.run(
            [
                "bash",
                "-c",
                f"log() {{ :; }}\n{extract_fn}\n{tidy_fn}\ngo_mod_tidy '{self.IMAGE}' '{repo}'",
            ],
            capture_output=True,
            text=True,
            check=False,
            env={
                **_clean_rhdh_env(),
                "PATH": f"{bin_dir}{os.pathsep}{coreutils}",
                "GO_MARKER": str(marker),
            },
        )
        assert result.returncode == 0, result.stderr
        marker_text = marker.read_text(encoding="utf-8")
        assert "args=mod tidy" in marker_text
        assert f"cwd={repo}" in marker_text
        assert "goroot=" in marker_text
        assert "/usr/lib/golang" in marker_text


class TestGoModUpdateApplies:
    """Operator is in scope on every branch. Must-gather Go starts at release-2.* and main."""

    @staticmethod
    def _applies(kind: str, branch: str) -> int:
        function = _extract_bash_function(MAIN_SCRIPT, "go_mod_update_applies")
        result = subprocess.run(
            [
                "bash",
                "-c",
                f"{function}\ngo_mod_update_applies {kind} {branch}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode

    def test_operator_all_branches(self) -> None:
        assert self._applies("rhdh-operator", "main") == 0
        assert self._applies("rhdh-operator", "release-2.1") == 0
        assert self._applies("rhdh-operator", "release-1.10") == 0

    def test_must_gather_golang_branches(self) -> None:
        assert self._applies("rhdh-must-gather", "main") == 0
        assert self._applies("rhdh-must-gather", "release-2.1") == 0
        assert self._applies("rhdh-must-gather", "release-1.10") == 1

    def test_write_go_mod_inserts_missing_toolchain(self, tmp_path: Path) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "write_go_mod_versions")
        go_mod = tmp_path / "go.mod"
        go_mod.write_text(
            "module example.com/must-gather\n\ngo 1.26.0\n\nrequire ()\n", encoding="utf-8"
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'{function}\ncd "$1" && write_go_mod_versions 1.26.0 1.26.7 0 1 && cat go.mod',
                "bash",
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert "go 1.26.0\ntoolchain go1.26.7\n" in result.stdout

    def test_write_go_mod_does_not_replace_when_flags_are_off(self, tmp_path: Path) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "write_go_mod_versions")
        go_mod = tmp_path / "go.mod"
        original = "module example.com/op\n\ngo 1.26.0\n\ntoolchain go1.26.10\n"
        go_mod.write_text(original, encoding="utf-8")
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'{function}\ncd "$1" && write_go_mod_versions 1.26.0 1.26.7 0 0 && cat go.mod',
                "bash",
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == original


class TestInPlaceRewrites:
    """The readme and catalog-tag rewrites edit a file in place."""

    @staticmethod
    def _run(function: str, call: str, workdir: Path) -> "subprocess.CompletedProcess[str]":
        return subprocess.run(
            ["bash", "-c", f'{function}\ncd "$1" && {call}', "bash", str(workdir)],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_update_nvm_releases_readme_rewrites_every_mention(self, tmp_path: Path) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "update_nvm_releases_readme")
        readme = tmp_path / "README.adoc"
        readme.write_text(
            "As of 2026/01/15, this version is `v22.1.0`.\n"
            "\n"
            "The latest RPM is `v22.1.0`.\n"
            "\n"
            "NODE_HEADERS_VERSION=v22.1.0\n"
            "\n"
            "----\n"
            "$ node --version\n"
            "v22.1.0\n"
            "----\n",
            encoding="utf-8",
        )

        result = self._run(function, "update_nvm_releases_readme README.adoc v24.9.0", tmp_path)

        assert result.returncode == 0, result.stderr
        text = readme.read_text(encoding="utf-8")
        assert text.startswith("As of ")
        assert "this version is `v24.9.0`" in text
        assert "The latest RPM is `v24.9.0`." in text
        assert "NODE_HEADERS_VERSION=v24.9.0" in text
        assert "\nv24.9.0\n----\n" in text
        assert "v22.1.0" not in text
        assert not (tmp_path / "README.adoc.bak").exists()

    def test_rewrite_catalog_additional_tags_rewrites_only_the_node_pin(
        self, tmp_path: Path
    ) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "rewrite_catalog_additional_tags")
        containerfile = tmp_path / "builder.Containerfile"
        containerfile.write_text(
            "FROM registry.access.redhat.com/ubi9/nodejs-22:latest\n"
            'LABEL version="1.9" release="3"\n'
            'LABEL konflux.additional-tags="1.9-3,node-v22.1.0"\n',
            encoding="utf-8",
        )

        result = self._run(
            function, "rewrite_catalog_additional_tags builder.Containerfile 24.9.0", tmp_path
        )

        assert result.returncode == 0, result.stderr
        text = containerfile.read_text(encoding="utf-8")
        assert 'konflux.additional-tags="1.9-3,node-v24.9.0"' in text
        assert 'version="1.9" release="3"' in text
        assert "node-v22.1.0" not in text
        assert not (tmp_path / "builder.Containerfile.bak").exists()


class TestGoDirectiveReleaseBranchScope:
    """The go directive moves on main only; release branches take toolchain only."""

    @staticmethod
    def _allowed(branch: str) -> int:
        function = _extract_bash_function(MAIN_SCRIPT, "go_directive_bump_allowed")
        result = subprocess.run(
            ["bash", "-c", f"{function}\ngo_directive_bump_allowed {branch}"],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode

    def test_main_allowed(self) -> None:
        assert self._allowed("main") == 0

    def test_release_branches_not_allowed(self) -> None:
        assert self._allowed("release-2.1") == 1
        assert self._allowed("release-1.10") == 1

    def test_missing_branch_not_allowed(self) -> None:
        assert self._allowed("") == 1

    def test_update_gates_the_go_bump_on_the_branch(self) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "update_operator_go_mod")
        assert 'go_directive_bump_allowed "${branch}"' in function

    def test_update_tidies_and_commits_go_sum(self) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "update_operator_go_mod")
        assert 'go_mod_tidy "${image}" "${repo_dir}"' in function
        assert "git checkout -- go.mod go.sum" in function
        assert "mod_paths=(go.mod go.sum)" in function
        assert "mod_paths+=(.github/renovate.json)" in function
        assert (
            'chore: align go.mod with ${image%%:*} go${go_full} [skip-build]" "${mod_paths[@]}"'
            in function
        )

    def test_update_rejects_a_tidy_that_moves_the_go_directive(self) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "update_operator_go_mod")
        assert 'local expected_go="${current_go}"' in function
        assert 'expected_go="${go_lang}"' in function
        # The main flow computes expected_go before its tidy call (the repair
        # path has its own earlier tidy with target_go).
        main_tidy = function.rindex("go mod tidy failed; restoring")
        assert function.index('local expected_go="${current_go}"') < main_tidy

    def test_tidy_runs_in_the_toolset_image(self) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "go_mod_tidy_once")
        assert '"${goroot}/bin/go" mod tidy' in function
        assert "GOTOOLCHAIN=local" in function

    def test_go_mod_tidy_retries_transient_failures(self) -> None:
        """A proxy hiccup on the first attempts must not cost the bump."""
        script = (
            "calls=0\n"
            'log() { echo "log: $*"; }\n'
            "sleep() { :; }\n"
            "go_mod_tidy_once() { calls=$((calls + 1)); "
            "if [ \"$calls\" -lt 3 ]; then echo 'stream error' >&2; return 1; fi; }\n"
            + _extract_bash_function(MAIN_SCRIPT, "go_mod_tidy")
            + "\ngo_mod_tidy img /repo; rc=$?; "
            + '[ "$calls" -eq 3 ] && [ "$rc" -eq 0 ]\n'
        )
        result = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
            env=_clean_rhdh_env(),
        )
        assert result.returncode == 0, result.stderr
        assert "retrying" in result.stdout

    def test_go_mod_tidy_reports_last_failure(self) -> None:
        """Every attempt failing logs the output instead of swallowing it."""
        script = (
            'log() { echo "log: $*"; }\n'
            "sleep() { :; }\n"
            "go_mod_tidy_once() { echo 'stream error: x/net zip' >&2; return 1; }\n"
            + _extract_bash_function(MAIN_SCRIPT, "go_mod_tidy")
            + '\ngo_mod_tidy img /repo; rc=$?; [ "$rc" -eq 1 ]\n'
        )
        result = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
            env=_clean_rhdh_env(),
        )
        assert result.returncode == 0, result.stderr
        assert "3 attempts" in result.stdout
        assert "stream error: x/net zip" in result.stdout


class TestGoModGodebugPin:
    """Main keeps godebug equal to the go directive; release branches never move it."""

    @staticmethod
    def _write(tmp_path: Path, original: str, *args: str) -> str:
        functions = "\n\n".join(
            _extract_bash_function(MAIN_SCRIPT, name)
            for name in ("go_mod_godebug_default", "write_go_mod_versions")
        )
        (tmp_path / "go.mod").write_text(original, encoding="utf-8")
        call = " ".join(args)
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'{functions}\ncd "$1" && write_go_mod_versions {call} && cat go.mod',
                "bash",
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    def test_pin_moves_with_the_go_bump(self, tmp_path: Path) -> None:
        out = self._write(
            tmp_path,
            "module example.com/m\n\ngo 1.26.0\n\ntoolchain go1.26.11\n\ngodebug default=go1.26\n",
            "1.27.0",
            "1.27.4",
            "1",
            "1",
            "1",
        )
        assert "\ngo 1.27.0\n" in out
        assert "\ntoolchain go1.27.4\n" in out
        assert "\ngodebug default=go1.27\n" in out

    def test_stale_pin_is_repaired_without_a_go_bump(self, tmp_path: Path) -> None:
        out = self._write(
            tmp_path,
            "module example.com/m\n\ngo 1.27.0\n\ntoolchain go1.27.4\n\ngodebug default=go1.26\n",
            "1.27.0",
            "1.27.4",
            "0",
            "0",
            "1",
        )
        assert "godebug default=go1.27\n" in out
        assert "default=go1.26" not in out

    def test_pin_is_inserted_when_absent(self, tmp_path: Path) -> None:
        out = self._write(
            tmp_path,
            "module example.com/m\n\ngo 1.27.0\n\ntoolchain go1.27.4\n",
            "1.27.0",
            "1.27.4",
            "0",
            "0",
            "1",
        )
        assert "godebug default=go1.27" in out

    def test_pin_is_left_alone_when_the_flag_is_off(self, tmp_path: Path) -> None:
        original = (
            "module example.com/m\n\ngo 1.27.0\n\ntoolchain go1.27.4\n\ngodebug default=go1.25\n"
        )
        out = self._write(tmp_path, original, "1.27.0", "1.27.4", "0", "0", "0")
        assert out == original

    def test_other_godebug_settings_survive(self, tmp_path: Path) -> None:
        out = self._write(
            tmp_path,
            "module example.com/m\n\ngo 1.27.0\n\ntoolchain go1.27.4\n"
            "\ngodebug default=go1.26 tlsmlkem=0\n",
            "1.27.0",
            "1.27.4",
            "0",
            "0",
            "1",
        )
        assert "godebug default=go1.27 tlsmlkem=0\n" in out

    @pytest.mark.parametrize(
        ("go_version", "expected"),
        (("1.27.4", "go1.27"), ("1.28.0", "go1.28"), ("", "")),
    )
    def test_default_derives_from_the_go_version(self, go_version: str, expected: str) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "go_mod_godebug_default")
        result = subprocess.run(
            ["bash", "-c", f"{function}\ngo_mod_godebug_default '{go_version}'"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == expected

    def test_update_passes_the_godebug_flag(self) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "update_operator_go_mod")
        assert '"${bump_go}" "${bump_toolchain}" "${bump_godebug}"' in function
        assert "go_mod_godebug_pin" in function
