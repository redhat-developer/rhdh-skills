"""Tests for the rhdh-base-images shell interfaces."""

from __future__ import annotations

import os
import re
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

    def test_node_version_from_image_surfaces_runtime_stderr(self, tmp_path: Path) -> None:
        """A failing container runtime must say why, not fail silently (RHIDP-18915)."""
        function = _extract_bash_function(MAIN_SCRIPT, "node_version_from_image")
        stub = tmp_path / "podman"
        stub.write_text(
            "#!/usr/bin/env bash\necho 'pasta layer failed: no /dev/net/tun' >&2\nexit 1\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        result = subprocess.run(
            [
                "bash",
                "-c",
                "node_version_from_image_rpmdb() { return 1; }\n"
                f'warn() {{ echo "[WARN] $*" >&2; }}\n{function}\n'
                "node_version_from_image registry.example.com/ubi10/nodejs-24:10.3",
            ],
            capture_output=True,
            text=True,
            check=False,
            env={**_clean_rhdh_env(), "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""
        assert "[WARN]" in result.stderr
        assert "pasta layer failed" in result.stderr
        assert "nodejs-24:10.3" in result.stderr

    def test_node_version_from_image_returns_version(self, tmp_path: Path) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "node_version_from_image")
        stub = tmp_path / "podman"
        stub.write_text(
            "#!/usr/bin/env bash\necho 'v24.22.1'\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        result = subprocess.run(
            [
                "bash",
                "-c",
                "node_version_from_image_rpmdb() { return 1; }\n"
                f'warn() {{ echo "[WARN] $*" >&2; }}\n{function}\n'
                "node_version_from_image registry.example.com/ubi10/nodejs-24:10.3",
            ],
            capture_output=True,
            text=True,
            check=False,
            env={**_clean_rhdh_env(), "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == "v24.22.1"
        assert result.stderr == ""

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
        assert "latest released" in skill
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

    def test_skill_forbids_go_toolchain_downgrade(self) -> None:
        skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        assert "Never lower `go` or `toolchain`" in skill
        script = MAIN_SCRIPT.read_text(encoding="utf-8")
        assert "will not downgrade" in script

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
        assert (
            'chore: align go.mod with ${image%%:*} go${go_full} [skip-build]" go.mod go.sum'
            in function
        )

    def test_update_rejects_a_tidy_that_moves_the_go_directive(self) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "update_operator_go_mod")
        assert 'local expected_go="${current_go}"' in function
        assert 'expected_go="${go_lang}"' in function
        assert function.index("expected_go") < function.index('go_mod_tidy "${image}"')

    def test_tidy_runs_in_the_toolset_image(self) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "go_mod_tidy")
        assert "--entrypoint go" in function
        assert "mod tidy" in function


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


class TestScriptVersionAndFreshness:
    """An installed copy that lags rhdh-skills main must say so before it edits."""

    def test_version_flag_prints_the_stamp(self) -> None:
        script = MAIN_SCRIPT.read_text(encoding="utf-8")
        stamp = re.search(r"^SCRIPT_VERSION=(.+)$", script, re.MULTILINE)
        assert stamp is not None, "SCRIPT_VERSION is missing"
        result = subprocess.run(
            _shell_script_cmd(MAIN_SCRIPT, "--version"),
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == f"base-images-and-rpms.sh {stamp.group(1).strip(chr(34))}"

    @staticmethod
    def _freshness(upstream: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
        stub = tmp_path / "curl"
        stub.write_text(
            "#!/usr/bin/env bash\ncat <<'BODY'\n" + upstream + "BODY\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        functions = "\n\n".join(
            _extract_bash_function(MAIN_SCRIPT, name)
            for name in ("script_version_of", "check_script_freshness")
        )
        return subprocess.run(
            [
                "bash",
                "-c",
                "SCRIPT_VERSION=2\n"
                'SCRIPT_UPSTREAM_URL="https://example.invalid/base-images-and-rpms.sh"\n'
                "NO_VERSION_CHECK=0\n"
                'warn() { echo "[WARN] $*" >&2; }\n'
                f"{functions}\n"
                "check_script_freshness",
            ],
            capture_output=True,
            text=True,
            check=False,
            env={
                **_clean_rhdh_env(),
                "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            },
        )

    def test_warns_when_upstream_is_newer(self, tmp_path: Path) -> None:
        result = self._freshness("SCRIPT_VERSION=3\n", tmp_path)
        assert result.returncode == 0, result.stderr
        assert "[WARN]" in result.stderr
        assert "version 2" in result.stderr
        assert "npx skills add redhat-developer/rhdh-skills --global" in result.stderr

    def test_silent_when_up_to_date(self, tmp_path: Path) -> None:
        result = self._freshness("SCRIPT_VERSION=2\n", tmp_path)
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""

    def test_silent_when_upstream_has_no_stamp(self, tmp_path: Path) -> None:
        result = self._freshness("#!/usr/bin/env bash\necho hi\n", tmp_path)
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""

    def test_skill_documents_the_freshness_preflight(self) -> None:
        skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        assert "--version" in skill
        assert "npx skills add redhat-developer/rhdh-skills --global" in skill


class TestGoDirectiveAfterBranchCut:
    """go ahead of the frozen godebug pin means the directive moved after cut."""

    @staticmethod
    def _check(branch: str, contents: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
        go_mod = tmp_path / "go.mod"
        go_mod.write_text(contents, encoding="utf-8")
        functions = "\n\n".join(
            _extract_bash_function(MAIN_SCRIPT, name)
            for name in (
                "go_directive_bump_allowed",
                "go_mod_value",
                "go_mod_godebug_pin",
                "go_mod_godebug_default",
                "check_go_directive_after_branch_cut",
            )
        )
        return subprocess.run(
            [
                "bash",
                "-c",
                'warn() { echo "[WARN] $*" >&2; }\n'
                f"{functions}\n"
                'check_go_directive_after_branch_cut rhdh-must-gather "$2" "$1"',
                "bash",
                str(go_mod),
                branch,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_reports_the_shape_of_pr_648(self, tmp_path: Path) -> None:
        result = self._check(
            "release-2.1",
            "module example.com/m\n\ngo 1.27.0\n\ntoolchain go1.27.4\n\ngodebug default=go1.26\n",
            tmp_path,
        )
        assert result.returncode == 0, result.stderr
        assert "go 1.27.0" in result.stderr
        assert "release-2.1" in result.stderr
        assert "revert it to the branch-cut version" in result.stderr

    def test_silent_when_pin_matches_the_directive(self, tmp_path: Path) -> None:
        result = self._check(
            "release-2.1",
            "module example.com/m\n\ngo 1.26.0\n\ntoolchain go1.27.4\n\ngodebug default=go1.26\n",
            tmp_path,
        )
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""

    def test_silent_without_a_pin(self, tmp_path: Path) -> None:
        result = self._check(
            "release-2.1",
            "module example.com/m\n\ngo 1.27.0\n\ntoolchain go1.27.4\n",
            tmp_path,
        )
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""

    def test_silent_on_main(self, tmp_path: Path) -> None:
        result = self._check(
            "main",
            "module example.com/m\n\ngo 1.27.0\n\ntoolchain go1.27.4\n\ngodebug default=go1.26\n",
            tmp_path,
        )
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""

    def test_update_checks_before_editing(self) -> None:
        function = _extract_bash_function(MAIN_SCRIPT, "update_operator_go_mod")
        assert 'check_go_directive_after_branch_cut "${kind}" "${branch}"' in function


class TestGoDirectivePostRunAssertion:
    """Nothing in a run may move a release branch's go directive."""

    @staticmethod
    def _verify(
        branch: str, before: str, after: str, tmp_path: Path
    ) -> subprocess.CompletedProcess[str]:
        (tmp_path / "go.mod").write_text(
            f"module example.com/m\n\ngo {after}\n\ntoolchain go1.27.4\n", encoding="utf-8"
        )
        functions = "\n\n".join(
            _extract_bash_function(MAIN_SCRIPT, name)
            for name in (
                "go_directive_bump_allowed",
                "go_mod_value",
                "verify_go_directive_unchanged",
            )
        )
        return subprocess.run(
            [
                "bash",
                "-c",
                "FAILURES=0\n"
                'STATUS_FILE=""\n'
                'warn() { echo "[WARN] $*" >&2; }\n'
                'status_fail() { FAILURES=$((FAILURES + 1)); warn "$4"; }\n'
                f"{functions}\n"
                'verify_go_directive_unchanged rhdh-must-gather "$1" "$2" "$3"\n'
                'echo "failures=${FAILURES}"',
                "bash",
                branch,
                before,
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_fails_the_component_when_the_directive_moved(self, tmp_path: Path) -> None:
        result = self._verify("release-2.1", "1.26.0", "1.27.0", tmp_path)
        assert result.returncode == 0, result.stderr
        assert "moved from 1.26.0 to 1.27.0" in result.stderr
        assert "failures=1" in result.stdout

    def test_silent_when_unchanged(self, tmp_path: Path) -> None:
        result = self._verify("release-2.1", "1.26.0", "1.26.0", tmp_path)
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""
        assert "failures=0" in result.stdout

    def test_silent_on_main(self, tmp_path: Path) -> None:
        result = self._verify("main", "1.26.0", "1.27.0", tmp_path)
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""
        assert "failures=0" in result.stdout

    def test_run_snapshots_before_the_base_image_step(self) -> None:
        script = MAIN_SCRIPT.read_text(encoding="utf-8")
        assert 'go_before=$(go_mod_value go "${repo_dir}/go.mod")' in script
        assert script.index("go_before=") < script.index('update_base_images "${repo_dir}"')
        assert (
            'verify_go_directive_unchanged "${kind}" "${local_git_branch}" "${go_before}"' in script
        )
