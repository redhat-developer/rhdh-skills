"""Exercise the standalone rehearsal CLI against local, unrelated Git repos."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import git_env

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = PROJECT_ROOT / "skills" / "ci" / "fullsend-rehearse" / "scripts" / "rehearse.py"


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        env=git_env(
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="Rehearsal test",
            GIT_AUTHOR_EMAIL="rehearsal@example.invalid",
            GIT_COMMITTER_NAME="Rehearsal test",
            GIT_COMMITTER_EMAIL="rehearsal@example.invalid",
        ),
        capture_output=True,
        text=True,
        check=check,
        timeout=20,
    )


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "--all")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


@pytest.fixture
def cli(tmp_path):
    """Use an unrelated cwd and a caller home without any real credentials."""
    home = tmp_path / "caller-home"
    home.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_CACHE_HOME": str(home / "cache"),
        "XDG_DATA_HOME": str(home / "data"),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }

    def run(*args, extra_env=None, helper=SCRIPT):
        return subprocess.run(
            [sys.executable, str(helper), *map(str, args)],
            cwd=tmp_path,
            env={**env, **(extra_env or {})},
            capture_output=True,
            text=True,
            timeout=20,
        )

    return run


@pytest.fixture
def repo_factory(tmp_path):
    def create(
        name="source",
        agent=".fullsend/agents/fix-nightly.md",
        validator=".fullsend/validators/validate_result.py",
    ):
        repo = tmp_path / name
        repo.mkdir()
        _git(repo, "init")
        files = {
            ".gitignore": "ignored.txt\n",
            "README.md": f"{name}\n",
            agent: "Repair the supplied local fixture.\n",
            validator: (
                "import json, pathlib, sys\n"
                "assert json.loads(pathlib.Path(sys.argv[1]).read_text()) == {'fixed': True}\n"
                "print('validation-ok')\n"
            ),
            ".github/workflows/rehearse.yml": (
                "name: rehearsal\non: workflow_dispatch\njobs:\n"
                "  local:\n    runs-on: ubuntu-latest\n"
                "    steps:\n      - uses: example/fullsend@v1\n"
            ),
            ".github/workflows/unrelated.yml": "name: unrelated\non: push\njobs: {}\n",
        }
        for filename, content in files.items():
            path = repo / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        _commit(repo, "Initial local fixture")
        return repo

    return create


@pytest.fixture
def source(repo_factory):
    return repo_factory()


@pytest.fixture
def installed_skill(tmp_path):
    installed = tmp_path / "installed-skill"
    shutil.copytree(SCRIPT.parents[1], installed)
    (installed / "references" / "snapshot-fixture.txt").write_text("Installed skill evidence\n")
    return installed


def _json(result, expected=0):
    assert result.returncode == expected, result.stderr or result.stdout
    return json.loads(result.stdout)


def _prepare(cli, source, workspace, *args, helper=SCRIPT):
    result = cli(
        "prepare", "--repo", source, "--ref", "HEAD", "--workspace", workspace, *args, helper=helper
    )
    _json(result)
    return json.loads((workspace / "run.json").read_text())


def test_prepare_transfers_a_pr_commit_available_only_in_fetch_head(cli, source, tmp_path):
    peer = tmp_path / "pr-fork"
    _git(source, "clone", "--no-local", str(source), str(peer))
    (peer / "pr-change.txt").write_text("Only the pull request contains this change.\n")
    revision = _commit(peer, "Pull request change")
    _git(source, "fetch", str(peer), revision)
    before_refs = _git(source, "show-ref").stdout
    assert revision not in before_refs
    assert _git(source, "rev-parse", "FETCH_HEAD").stdout.strip() == revision

    workspace = tmp_path / "rehearsal"
    result = cli("prepare", "--repo", source, "--ref", revision, "--workspace", workspace)
    assert result.returncode == 0, result.stdout
    for name in ("control", "target"):
        assert _git(workspace / name, "rev-parse", "HEAD").stdout.strip() == revision
        assert (workspace / name / "pr-change.txt").is_file()
    assert _git(source, "show-ref").stdout == before_refs


def _check(cli, workspace, name, code="print('check-ok')", *options, helper=SCRIPT):
    return cli(
        "check",
        "--workspace",
        workspace,
        "--name",
        name,
        *options,
        "--",
        sys.executable,
        "-c",
        code,
        helper=helper,
    )


def _receipt(workspace, name):
    return json.loads((workspace / "evidence" / f"{name}.json").read_text())


def _report(cli, workspace, status, *, helper=SCRIPT):
    report = _json(
        cli("report", "--workspace", workspace, helper=helper), 0 if status == "passed" else 1
    )
    assert report["status"] == status
    assert json.loads((workspace / "report.json").read_text()) == report
    assert (workspace / "report.md").read_text().strip()
    return report


@pytest.mark.parametrize("dirty", [False, True])
def test_inspect_lists_only_tracked_fullsend_and_referencing_workflows(cli, source, dirty):
    revision = _git(source, "rev-parse", "HEAD").stdout.strip()
    if dirty:
        (source / "README.md").write_text("Uncommitted caller work\n")
        (source / ".fullsend" / "untracked.md").write_text("Not committed\n")
    before = _git(source, "status", "--porcelain").stdout

    inspected = _json(cli("inspect", "--repo", source, "--ref", "HEAD"))

    assert inspected["revision"] == revision
    assert inspected["dirty"] is dirty
    assert set(inspected["files"]) == {
        ".fullsend/agents/fix-nightly.md",
        ".fullsend/validators/validate_result.py",
        ".github/workflows/rehearse.yml",
    }
    assert _git(source, "status", "--porcelain").stdout == before
    assert _git(source, "rev-parse", "HEAD").stdout.strip() == revision


def test_inspect_reads_requested_revision_without_checking_it_out(cli, source):
    revision = _git(source, "rev-parse", "HEAD").stdout.strip()
    added = source / ".fullsend" / "new-agent.md"
    added.write_text("Only present in the newer revision\n")
    current = _commit(source, "Another agent")

    inspected = _json(cli("inspect", "--repo", source, "--ref", revision))

    assert inspected["revision"] == revision
    assert ".fullsend/new-agent.md" not in inspected["files"]
    assert _git(source, "rev-parse", "HEAD").stdout.strip() == current
    assert added.exists()


def test_inspect_rejects_unknown_ref_without_changing_source(cli, source):
    revision = _git(source, "rev-parse", "HEAD").stdout.strip()
    (source / "README.md").write_text("Keep this work\n")
    before = _git(source, "status", "--porcelain").stdout

    result = cli("inspect", "--repo", source, "--ref", "does-not-exist")

    assert result.returncode != 0
    assert _git(source, "rev-parse", "HEAD").stdout.strip() == revision
    assert _git(source, "status", "--porcelain").stdout == before
    assert (source / "README.md").read_text() == "Keep this work\n"


@pytest.mark.parametrize("inherited", ["git-dir", "work-tree", "dynamic-config"])
def test_inspect_and_prepare_ignore_foreign_git_environment(
    cli, source, repo_factory, tmp_path, inherited
):
    foreign = repo_factory(name="foreign")
    (foreign / "README.md").write_text("Uncommitted foreign work\n")
    (foreign / "untracked.txt").write_text("Private foreign work\n")
    foreign_revision = _git(foreign, "rev-parse", "HEAD").stdout.strip()
    foreign_status = _git(foreign, "status", "--porcelain").stdout
    foreign_config = (foreign / ".git" / "config").read_bytes()
    revision = _git(source, "rev-parse", "HEAD").stdout.strip()
    environments = {
        "git-dir": {"GIT_DIR": str(foreign / ".git")},
        "work-tree": {"GIT_WORK_TREE": str(foreign)},
        "dynamic-config": {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.worktree",
            "GIT_CONFIG_VALUE_0": str(foreign),
        },
    }
    workspace = tmp_path / "workspace"

    inspected = _json(
        cli("inspect", "--repo", source, "--ref", "HEAD", extra_env=environments[inherited])
    )
    prepared = _json(
        cli(
            "prepare",
            "--repo",
            source,
            "--ref",
            "HEAD",
            "--workspace",
            workspace,
            extra_env=environments[inherited],
        )
    )

    assert inspected["revision"] == revision
    assert inspected["dirty"] is False
    assert prepared["control_revision"] == revision
    assert prepared["target_revision"] == revision
    for clone in (workspace / "control", workspace / "target"):
        assert _git(clone, "rev-parse", "HEAD").stdout.strip() == revision
        assert (clone / "README.md").read_text() == "source\n"
    assert _git(source, "rev-parse", "HEAD").stdout.strip() == revision
    assert not _git(source, "status", "--porcelain").stdout.strip()
    assert _git(foreign, "rev-parse", "HEAD").stdout.strip() == foreign_revision
    assert _git(foreign, "status", "--porcelain").stdout == foreign_status
    assert (foreign / ".git" / "config").read_bytes() == foreign_config
    assert (foreign / "README.md").read_text() == "Uncommitted foreign work\n"
    assert (foreign / "untracked.txt").read_text() == "Private foreign work\n"


def test_prepare_creates_detached_independent_clones_without_dirty_caller_work(
    cli, source, tmp_path
):
    revision = _git(source, "rev-parse", "HEAD").stdout.strip()
    (source / "README.md").write_text("Dirty tracked caller content\n")
    (source / "untracked.txt").write_text("Private caller work\n")
    (source / "ignored.txt").write_text("Ignored caller content\n")
    before = _git(source, "status", "--porcelain", "--ignored").stdout
    workspace = tmp_path / "workspace"

    run = _prepare(cli, source, workspace, "--runner", "linux-local")

    assert run["control_revision"] == revision
    assert run["target_revision"] == revision
    assert run["required_checks"] == ["agent-output", "validation"]
    assert run["runner"] == "linux-local"
    assert (workspace / "evidence").is_dir()
    for name in ("control", "target"):
        clone = workspace / name
        assert (clone / ".git").is_dir(), "A linked worktree is not an independent clone"
        assert _git(clone, "rev-parse", "HEAD").stdout.strip() == revision
        assert _git(clone, "symbolic-ref", "-q", "HEAD", check=False).returncode != 0
        assert not _git(clone, "remote").stdout.strip()
        assert not _git(clone, "status", "--porcelain").stdout.strip()
        assert (clone / "README.md").read_text() == "source\n"
        assert not (clone / "untracked.txt").exists()
        assert not (clone / "ignored.txt").exists()
        assert not (clone / ".git" / "objects" / "info" / "alternates").exists()
    (workspace / "target" / "README.md").write_text("Target-only change\n")
    assert (workspace / "control" / "README.md").read_text() == "source\n"
    assert _git(source, "status", "--porcelain", "--ignored").stdout == before
    assert (source / "README.md").read_text() == "Dirty tracked caller content\n"
    assert (source / "untracked.txt").read_text() == "Private caller work\n"
    assert (source / "ignored.txt").read_text() == "Ignored caller content\n"


def test_prepare_pins_separate_control_and_target_revisions(cli, source, repo_factory, tmp_path):
    control_revision = _git(source, "rev-parse", "HEAD").stdout.strip()
    (source / "README.md").write_text("Newer control content\n")
    _commit(source, "Newer control")
    target = repo_factory(name="unrelated-target", validator="tools/verify/output.py")
    target_revision = _git(target, "rev-parse", "HEAD").stdout.strip()
    (target / "README.md").write_text("Newer target content\n")
    _commit(target, "Newer target")
    workspace = tmp_path / "workspace"

    _json(
        cli(
            "prepare",
            "--repo",
            source,
            "--ref",
            control_revision,
            "--target-repo",
            target,
            "--target-ref",
            target_revision,
            "--workspace",
            workspace,
        )
    )

    run = json.loads((workspace / "run.json").read_text())
    assert run["control_revision"] == control_revision
    assert run["target_revision"] == target_revision
    assert (workspace / "control" / "README.md").read_text() == "source\n"
    assert (workspace / "target" / "README.md").read_text() == "unrelated-target\n"
    assert _git(workspace / "target", "rev-parse", "HEAD").stdout.strip() == target_revision
    assert not _git(workspace / "target", "remote").stdout.strip()


@pytest.mark.parametrize("existing_name", ["keep.txt", ".keep"])
def test_prepare_refuses_nonempty_workspace_without_overwriting(
    cli, source, tmp_path, existing_name
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    existing = workspace / existing_name
    existing.write_text("Do not replace\n")

    result = cli("prepare", "--repo", source, "--ref", "HEAD", "--workspace", workspace)

    assert result.returncode != 0
    assert existing.read_text() == "Do not replace\n"
    assert set(workspace.iterdir()) == {existing}


def test_prepare_rejects_bad_ref_without_changing_source(cli, source, tmp_path):
    revision = _git(source, "rev-parse", "HEAD").stdout.strip()
    result = cli(
        "prepare",
        "--repo",
        source,
        "--ref",
        "does-not-exist",
        "--workspace",
        tmp_path / "workspace",
    )

    assert result.returncode != 0
    assert _git(source, "rev-parse", "HEAD").stdout.strip() == revision
    assert not _git(source, "status", "--porcelain").stdout.strip()


def test_prepare_freezes_entire_installed_skill_with_hashes_and_standalone_helper(
    cli, source, installed_skill, tmp_path
):
    workspace = tmp_path / "workspace"
    run = _prepare(cli, source, workspace, helper=installed_skill / "scripts" / "rehearse.py")

    assert run["helper"] == "skill/scripts/rehearse.py"
    frozen = workspace / "skill"
    expected_files = {
        path.relative_to(installed_skill).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in installed_skill.rglob("*")
        if path.is_file()
    }
    assert run["skill_files"] == expected_files
    assert {
        path.relative_to(frozen).as_posix() for path in frozen.rglob("*") if path.is_file()
    } == set(expected_files)
    for path in frozen.rglob("*"):
        assert not path.is_symlink()
        if path.is_file():
            relative = path.relative_to(frozen).as_posix()
            assert hashlib.sha256(path.read_bytes()).hexdigest() == expected_files[relative]
    frozen_helper = workspace / run["helper"]
    help_result = cli("--help", helper=frozen_helper)
    assert help_result.returncode == 0, help_result.stderr or help_result.stdout


def test_frozen_helper_is_unaffected_by_changes_to_original_installed_skill(
    cli, source, installed_skill, tmp_path
):
    workspace = tmp_path / "workspace"
    installed_helper = installed_skill / "scripts" / "rehearse.py"
    run = _prepare(cli, source, workspace, "--require", "validation", helper=installed_helper)
    frozen_helper = workspace / run["helper"]
    frozen_contents = frozen_helper.read_bytes()

    installed_helper.write_text("raise SystemExit(89)\n")
    (installed_skill / "SKILL.md").write_text("Changed instructions after prepare\n")

    assert cli("--help", helper=installed_helper).returncode == 89
    result = _check(cli, workspace, "validation", helper=frozen_helper)
    assert result.returncode == 0, result.stderr or result.stdout
    assert frozen_helper.read_bytes() == frozen_contents
    _report(cli, workspace, "passed", helper=frozen_helper)


@pytest.mark.parametrize("mutation", ["reference", "missing-reference", "helper", "running-helper"])
def test_load_rejects_changed_skill_snapshot_or_mismatched_helper_before_running(
    cli, source, installed_skill, tmp_path, mutation
):
    workspace = tmp_path / "workspace"
    installed_helper = installed_skill / "scripts" / "rehearse.py"
    run = _prepare(cli, source, workspace, helper=installed_helper)
    frozen_helper = workspace / run["helper"]
    helper = frozen_helper
    if mutation == "reference":
        (workspace / "skill" / "SKILL.md").write_text("Changed frozen instructions\n")
    elif mutation == "missing-reference":
        (workspace / "skill" / "references" / "snapshot-fixture.txt").unlink()
    elif mutation == "helper":
        frozen_helper.write_text(frozen_helper.read_text() + "\n# Changed frozen helper\n")
    else:
        installed_helper.write_text(
            installed_helper.read_text() + "\n# Different installed helper\n"
        )
        helper = installed_helper
    marker = tmp_path / "must-not-run"

    result = _check(
        cli,
        workspace,
        "validation",
        f"from pathlib import Path; Path({str(marker)!r}).touch()",
        helper=helper,
    )

    assert result.returncode != 0
    assert not marker.exists()
    guidance = (result.stdout + result.stderr).lower()
    assert "fresh" in guidance or "frozen" in guidance
    assert not (workspace / "evidence" / "validation.json").exists()


@pytest.mark.parametrize(
    ("agent", "validator"),
    [
        (".fullsend/agents/repair.md", ".fullsend/validators/check.py"),
        (".fullsend/tasks/triage/AGENT.md", "tools/local/verify_nightly.py"),
    ],
)
def test_real_agent_output_and_validation_work_across_repository_layouts(
    cli, repo_factory, tmp_path, agent, validator
):
    source = repo_factory(agent=agent, validator=validator)
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)

    output = _check(
        cli,
        workspace,
        "agent-output",
        "from pathlib import Path; Path('output.json').write_text('{\"fixed\": true}')",
        "--cwd",
        "output",
    )
    assert output.returncode == 0, output.stderr
    validation = cli(
        "check",
        "--workspace",
        workspace,
        "--name",
        "validation",
        "--",
        sys.executable,
        validator,
        workspace / "output" / "output.json",
    )
    assert validation.returncode == 0, validation.stderr

    for name in ("agent-output", "validation"):
        receipt = _receipt(workspace, name)
        assert receipt["name"] == name
        assert receipt["status"] == "passed"
        assert receipt["exit_code"] == 0
        assert receipt["expected_exit"] == 0
        assert receipt["assertion_errors"] == []
        assert receipt["timed_out"] is False
        assert receipt["command"][0] == sys.executable
        assert receipt["log"]
        assert (workspace / "evidence" / f"{name}.log").is_file()
    assert "validation-ok" in (workspace / "evidence" / "validation.log").read_text()
    assert not _git(workspace / "control", "status", "--porcelain").stdout.strip()
    _report(cli, workspace, "passed")


@pytest.mark.parametrize("cwd", [None, "target"])
def test_check_uses_selected_clone_as_cwd(cli, source, tmp_path, cwd):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    expected = workspace / (cwd or "control")
    options = ("--cwd", cwd) if cwd else ()

    result = _check(
        cli,
        workspace,
        "cwd",
        f"from pathlib import Path; assert Path.cwd() == Path({str(expected)!r}); print('cwd-ok')",
        *options,
    )

    assert result.returncode == 0, result.stderr
    assert _receipt(workspace, "cwd")["status"] == "passed"


def test_check_runs_unchanged_validator_from_workspace_iteration_directory(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace, "--require", "validation")
    iteration = workspace / "iterations" / "attempt-1"
    iteration.mkdir(parents=True)
    (iteration / "output.json").write_text('{"fixed": true}')

    result = cli(
        "check",
        "--workspace",
        workspace,
        "--name",
        "validation",
        "--cwd",
        "iterations/attempt-1",
        "--",
        sys.executable,
        workspace / "control" / ".fullsend" / "validators" / "validate_result.py",
        "output.json",
    )

    assert result.returncode == 0, result.stderr or result.stdout
    assert _receipt(workspace, "validation")["status"] == "passed"
    assert "validation-ok" in (workspace / "evidence" / "validation.log").read_text()
    _report(cli, workspace, "passed")


@pytest.mark.parametrize("kind", ["traversal", "absolute", "escaping-symlink", "missing", "file"])
def test_check_rejects_unsafe_or_non_directory_cwd_before_running(cli, source, tmp_path, kind):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    outside = tmp_path / "outside"
    outside.mkdir()
    choices = {
        "traversal": "../outside",
        "absolute": str(outside),
        "escaping-symlink": "escape",
        "missing": "missing-directory",
        "file": "run.json",
    }
    if kind == "escaping-symlink":
        (workspace / "escape").symlink_to(outside, target_is_directory=True)
    marker = tmp_path / "unsafe-cwd-ran"

    result = _check(
        cli,
        workspace,
        "unsafe-cwd",
        f"from pathlib import Path; Path({str(marker)!r}).touch()",
        "--cwd",
        choices[kind],
    )

    assert result.returncode != 0
    assert not marker.exists()


def test_check_isolates_home_xdg_and_filters_inherited_credentials(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    credentials = {
        "GH_TOKEN": "fake-gh-credential",
        "GITHUB_TOKEN": "fake-github-credential",
        "GITLAB_TOKEN": "fake-gitlab-credential",
        "AWS_SECRET_ACCESS_KEY": "fake-aws-credential",
        "OPENAI_API_KEY": "fake-openai-credential",
        "KUBECONFIG": str(tmp_path / "caller-kubeconfig"),
        "SSH_AUTH_SOCK": str(tmp_path / "caller-agent.sock"),
    }
    code = (
        "import json, os; "
        f"assert not any(key in os.environ for key in {list(credentials)!r}); "
        "keys = ['HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME', 'MODE', 'COUNT']; "
        "print(json.dumps({key: os.environ.get(key) for key in keys}))"
    )

    result = cli(
        "check",
        "--workspace",
        workspace,
        "--name",
        "environment",
        "--env",
        "MODE=offline",
        "--env",
        "COUNT=2",
        "--",
        sys.executable,
        "-c",
        code,
        extra_env=credentials,
    )

    assert result.returncode == 0, result.stderr
    assert _receipt(workspace, "environment")["environment_inputs"] == {
        "MODE": "offline",
        "COUNT": "2",
    }
    child_env = json.loads((workspace / "evidence" / "environment.log").read_text())
    assert child_env["MODE"] == "offline"
    assert child_env["COUNT"] == "2"
    home = Path(child_env["HOME"]).resolve()
    # Unset XDG variables are safe when their standard defaults use private HOME.
    paths = [home]
    for name, default in (
        ("XDG_CONFIG_HOME", ".config"),
        ("XDG_CACHE_HOME", ".cache"),
        ("XDG_DATA_HOME", ".local/share"),
    ):
        paths.append(Path(child_env[name] or home / default).resolve())
    for private_path in paths:
        assert workspace.resolve() in private_path.parents
        assert workspace / "control" not in private_path.parents
        assert workspace / "target" not in private_path.parents
    assert home.is_dir()
    assert home.stat().st_mode & 0o077 == 0


def test_check_allows_nonsecret_issue_author_input(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    result = _check(
        cli,
        workspace,
        "author-context",
        "import os; assert os.environ['ISSUE_AUTHOR'] == 'example-user'",
        "--env",
        "ISSUE_AUTHOR=example-user",
    )
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    "name",
    [
        "GITHUB_TOKEN",
        "AWS_SECRET_ACCESS_KEY",
        "OPENAI_API_KEY",
        "AUTHORIZATION",
        "GOOGLE_APPLICATION_CREDENTIALS",
    ],
)
def test_check_rejects_secret_environment_overrides_before_running(cli, source, tmp_path, name):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    marker = tmp_path / "should-not-run"

    result = _check(
        cli,
        workspace,
        "secret-env",
        f"from pathlib import Path; Path({str(marker)!r}).touch()",
        "--env",
        f"{name}=fake-secret-value",
    )

    assert result.returncode != 0
    assert not marker.exists()
    assert "fake-secret-value" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        pytest.param("ghp_" + "a" * 36, "ghp_" + "a" * 36, id="github-token"),
        pytest.param("github_pat_" + "b" * 36, "github_pat_" + "b" * 36, id="github-pat"),
        pytest.param("ATATT" + "c" * 36, "ATATT" + "c" * 36, id="atlassian-token"),
        pytest.param(
            "password=rehearsal-password-value", "rehearsal-password-value", id="password"
        ),
        pytest.param("token: rehearsal-token-value", "rehearsal-token-value", id="keyed-token"),
        pytest.param(
            '{"api_key": "rehearsal-api-value"}', "rehearsal-api-value", id="json-api-key"
        ),
        pytest.param(
            "Authorization: Bearer rehearsal-bearer-value", "rehearsal-bearer-value", id="bearer"
        ),
        pytest.param("Basic cmVoZWFyc2FsOnBhc3N3b3Jk", "cmVoZWFyc2FsOnBhc3N3b3Jk", id="basic"),
        pytest.param(
            "https://fixture-user:rehearsal-url-password@example.invalid/path",
            "rehearsal-url-password",
            id="url-credentials",
        ),
        pytest.param(
            "-----BEGIN PRIVATE KEY-----\nrehearsal-private-key-material\n-----END PRIVATE KEY-----",
            "rehearsal-private-key-material",
            id="private-key",
        ),
    ],
)
def test_check_redacts_secrets_from_output_commands_receipts_and_reports(
    cli, source, tmp_path, text, secret
):
    # Common-pattern redaction must not require reading inherited credential values.
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace, "--require", "redaction")
    code = (
        f"import sys; print({text!r}); "
        f"print({text!r}, file=sys.stderr); print('safe-visible-output')"
    )

    result = cli(
        "check",
        "--workspace",
        workspace,
        "--name",
        "redaction",
        "--env",
        "FIXTURE_NOTE=" + text,
        "--",
        sys.executable,
        "-c",
        code,
    )
    assert result.returncode == 0, result.stderr
    report_result = cli("report", "--workspace", workspace)
    _json(report_result)
    artifacts = [
        result.stdout,
        result.stderr,
        report_result.stdout,
        report_result.stderr,
        (workspace / "evidence" / "redaction.log").read_text(),
        (workspace / "evidence" / "redaction.json").read_text(),
        (workspace / "report.json").read_text(),
        (workspace / "report.md").read_text(),
    ]
    assert "safe-visible-output" in artifacts[4]
    for artifact in artifacts:
        assert secret not in artifact


def test_check_can_pass_exact_exit_two_handoff_with_repeated_literal_and_absence_assertions(
    cli, source, tmp_path
):
    workspace = tmp_path / "workspace"
    run = _prepare(cli, source, workspace, "--require", "handoff")
    frozen_helper = workspace / run["helper"]

    result = _check(
        cli,
        workspace,
        "handoff",
        "import sys; print('handoff [manual].ready'); "
        "print('next-step: inspect', file=sys.stderr); sys.exit(2)",
        "--expect-exit",
        "2",
        "--expect-output",
        "handoff [manual].ready",
        "--expect-output",
        "next-step: inspect",
        "--absent",
        "target/candidate.json",
        "--absent",
        "iterations/next-candidate.json",
        helper=frozen_helper,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    receipt = _receipt(workspace, "handoff")
    assert receipt["status"] == "passed"
    assert receipt["exit_code"] == 2
    assert receipt["expected_exit"] == 2
    assert receipt["expected_output"] == ["handoff [manual].ready", "next-step: inspect"]
    assert receipt["absent_paths"] == ["target/candidate.json", "iterations/next-candidate.json"]
    assert all(not (workspace / name).exists() for name in receipt["absent_paths"])
    assert receipt["timed_out"] is False
    assert receipt["assertion_errors"] == []
    assert receipt["control_clean"] is True
    _report(cli, workspace, "passed", helper=frozen_helper)


@pytest.mark.parametrize("ending", ["sys.exit(0)", "sys.exit(1)", "raise RuntimeError('crash')"])
def test_expected_handoff_exit_does_not_accept_another_exit_or_crash(cli, source, tmp_path, ending):
    workspace = tmp_path / "workspace"
    run = _prepare(cli, source, workspace, "--require", "handoff")
    frozen_helper = workspace / run["helper"]

    result = _check(
        cli,
        workspace,
        "handoff",
        f"import sys; print('handoff-ready', flush=True); {ending}",
        "--expect-exit",
        "2",
        "--expect-output",
        "handoff-ready",
        helper=frozen_helper,
    )

    assert result.returncode == 1
    receipt = _receipt(workspace, "handoff")
    assert receipt["status"] == "failed"
    assert receipt["expected_exit"] == 2
    assert receipt["exit_code"] == (0 if ending == "sys.exit(0)" else 1)
    assert receipt["assertion_errors"]
    _report(cli, workspace, "failed", helper=frozen_helper)


@pytest.mark.parametrize("missing", ["next-step: inspect", "handoff.*ready"])
def test_expected_output_requires_every_literal_not_a_regex(cli, source, tmp_path, missing):
    workspace = tmp_path / "workspace"
    run = _prepare(cli, source, workspace, "--require", "handoff")
    frozen_helper = workspace / run["helper"]

    result = _check(
        cli,
        workspace,
        "handoff",
        "import sys; print('handoff-ready'); sys.exit(2)",
        "--expect-exit",
        "2",
        "--expect-output",
        "handoff-ready",
        "--expect-output",
        missing,
        helper=frozen_helper,
    )

    assert result.returncode == 1
    receipt = _receipt(workspace, "handoff")
    assert receipt["status"] == "failed"
    assert receipt["exit_code"] == 2
    assert receipt["expected_exit"] == 2
    assert receipt["assertion_errors"]
    _report(cli, workspace, "failed", helper=frozen_helper)


@pytest.mark.parametrize("kind", ["present", "broken-symlink", "created-by-child"])
def test_absence_assertions_fail_for_existing_or_new_candidate_including_broken_symlink(
    cli, source, tmp_path, kind
):
    workspace = tmp_path / "workspace"
    run = _prepare(cli, source, workspace, "--require", "handoff")
    frozen_helper = workspace / run["helper"]
    candidate = workspace / "target" / "candidate.json"
    code = "import sys; print('handoff-ready'); sys.exit(2)"
    if kind == "present":
        candidate.write_text("Unexpected candidate\n")
    elif kind == "broken-symlink":
        candidate.symlink_to(workspace / "never-created.json")
        assert candidate.is_symlink() and not candidate.exists()
    else:
        code = (
            "import sys; from pathlib import Path; "
            "Path('candidate.json').write_text('Unexpected candidate'); "
            "print('handoff-ready'); sys.exit(2)"
        )

    result = _check(
        cli,
        workspace,
        "handoff",
        code,
        "--cwd",
        "target",
        "--expect-exit",
        "2",
        "--expect-output",
        "handoff-ready",
        "--absent",
        "target/missing-candidate.json",
        "--absent",
        "target/candidate.json",
        helper=frozen_helper,
    )

    assert result.returncode == 1
    receipt = _receipt(workspace, "handoff")
    assert receipt["status"] == "failed"
    assert receipt["exit_code"] == 2
    assert receipt["expected_exit"] == 2
    assert receipt["assertion_errors"]
    assert candidate.exists() or candidate.is_symlink()
    if kind == "broken-symlink":
        assert candidate.is_symlink()
    else:
        assert candidate.read_text() == (
            "Unexpected candidate\n" if kind == "present" else "Unexpected candidate"
        )
    _report(cli, workspace, "failed", helper=frozen_helper)


@pytest.mark.parametrize("suffix", ["json", "log"])
def test_absence_assertion_cannot_target_the_helpers_own_outputs(cli, source, tmp_path, suffix):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    result = _check(
        cli,
        workspace,
        "handoff",
        "raise RuntimeError('must not execute')",
        "--absent",
        f"evidence/handoff.{suffix}",
    )
    assert result.returncode == 1
    assert "own evidence outputs" in result.stdout
    assert not (workspace / "evidence/handoff.json").exists()
    assert not (workspace / "evidence/handoff.log").exists()


@pytest.mark.parametrize("kind", ["traversal", "absolute"])
def test_absence_paths_reject_traversal_and_absolute_paths_before_running(
    cli, source, tmp_path, kind
):
    workspace = tmp_path / "workspace"
    run = _prepare(cli, source, workspace)
    frozen_helper = workspace / run["helper"]
    absent = "../candidate.json" if kind == "traversal" else str(tmp_path / "candidate.json")
    marker = tmp_path / "unsafe-assertion-ran"

    result = _check(
        cli,
        workspace,
        "handoff",
        f"from pathlib import Path; Path({str(marker)!r}).touch()",
        "--absent",
        absent,
        helper=frozen_helper,
    )

    assert result.returncode != 0
    assert not marker.exists()


def test_expected_exit_does_not_turn_timeout_into_success(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    run = _prepare(cli, source, workspace, "--require", "handoff")
    frozen_helper = workspace / run["helper"]

    result = _check(
        cli,
        workspace,
        "handoff",
        "import time; print('handoff-ready', flush=True); time.sleep(10)",
        "--timeout",
        "1",
        "--expect-exit",
        "-9",
        "--expect-output",
        "handoff-ready",
        helper=frozen_helper,
    )

    assert result.returncode == 1
    receipt = _receipt(workspace, "handoff")
    assert receipt["status"] == "failed"
    assert receipt["expected_exit"] == -9
    assert receipt["exit_code"] == -9
    assert receipt["timed_out"] is True
    _report(cli, workspace, "failed", helper=frozen_helper)


def test_check_records_child_failure_and_report_prefers_failed_over_missing(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)

    result = _check(
        cli,
        workspace,
        "agent-output",
        "import sys; print('failure-evidence', file=sys.stderr); sys.exit(7)",
    )

    assert result.returncode == 1
    receipt = _receipt(workspace, "agent-output")
    assert receipt["status"] == "failed"
    assert receipt["exit_code"] == 7
    assert receipt["timed_out"] is False
    assert "failure-evidence" in (workspace / "evidence" / "agent-output.log").read_text()
    _report(cli, workspace, "failed")


def test_check_records_timeout_with_partial_output(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)

    result = _check(
        cli,
        workspace,
        "agent-output",
        "import time; print('before-timeout', flush=True); time.sleep(10)",
        "--timeout",
        "1",
    )

    assert result.returncode == 1
    receipt = _receipt(workspace, "agent-output")
    assert receipt["status"] == "failed"
    assert receipt["timed_out"] is True
    assert receipt["exit_code"] != 0
    assert "before-timeout" in (workspace / "evidence" / "agent-output.log").read_text()
    _report(cli, workspace, "failed")


@pytest.mark.parametrize("second_operation", ["check", "note"])
def test_receipt_names_cannot_be_reused_or_overwritten(cli, source, tmp_path, second_operation):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    assert _check(cli, workspace, "unique").returncode == 0
    receipt_path = workspace / "evidence" / "unique.json"
    log_path = workspace / "evidence" / "unique.log"
    original = (receipt_path.read_bytes(), log_path.read_bytes())
    marker = tmp_path / "duplicate-ran"

    if second_operation == "check":
        result = _check(
            cli,
            workspace,
            "unique",
            f"from pathlib import Path; Path({str(marker)!r}).touch()",
        )
    else:
        result = cli(
            "note",
            "--workspace",
            workspace,
            "--name",
            "unique",
            "--status",
            "skipped",
            "--reason",
            "A later note must not replace actual evidence",
        )

    assert result.returncode != 0
    assert not marker.exists()
    assert (receipt_path.read_bytes(), log_path.read_bytes()) == original


@pytest.mark.parametrize("name", ["../escape", "nested/name", ".."])
@pytest.mark.parametrize("operation", ["check", "note"])
def test_evidence_names_reject_path_traversal(cli, source, tmp_path, name, operation):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    marker = tmp_path / "invalid-name-ran"

    if operation == "check":
        result = _check(
            cli, workspace, name, f"from pathlib import Path; Path({str(marker)!r}).touch()"
        )
    else:
        result = cli(
            "note",
            "--workspace",
            workspace,
            "--name",
            name,
            "--status",
            "blocked",
            "--reason",
            "No evidence may escape its directory",
        )

    assert result.returncode != 0
    assert not marker.exists()
    assert not (workspace / "escape.json").exists()
    assert not list((workspace / "evidence").iterdir())


@pytest.mark.parametrize("status", ["blocked", "skipped", "simulated"])
def test_notes_preserve_status_and_never_count_as_required_success(cli, source, tmp_path, status):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    assert _check(cli, workspace, "agent-output").returncode == 0
    reason = "The external runner is not part of this offline rehearsal"

    result = cli(
        "note",
        "--workspace",
        workspace,
        "--name",
        "validation",
        "--status",
        status,
        "--reason",
        reason,
    )

    # A non-passing note may use exit 1; the persisted status is the contract.
    assert result.returncode == 0, result.stderr
    receipt = _receipt(workspace, "validation")
    assert receipt["name"] == "validation"
    assert receipt["status"] == status
    assert receipt["reason"] == reason
    _report(cli, workspace, "blocked")


def test_report_is_blocked_until_every_required_check_passes(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    _report(cli, workspace, "blocked")
    assert _check(cli, workspace, "unrelated").returncode == 0
    assert _check(cli, workspace, "agent-output").returncode == 0
    _report(cli, workspace, "blocked")
    assert _check(cli, workspace, "validation").returncode == 0
    _report(cli, workspace, "passed")


def test_repeated_require_options_replace_defaults_and_all_are_needed(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    run = _prepare(cli, source, workspace, "--require", "lint", "--require", "unit-tests")

    assert run["required_checks"] == ["lint", "unit-tests"]
    assert _check(cli, workspace, "lint").returncode == 0
    _report(cli, workspace, "blocked")
    assert _check(cli, workspace, "unit-tests").returncode == 0
    _report(cli, workspace, "passed")


def test_failed_nonrequired_iteration_does_not_poison_successful_required_checks(
    cli, source, tmp_path
):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace, "--require", "final-output", "--require", "validation")

    failed = _check(cli, workspace, "iteration-1", "import sys; sys.exit(7)")

    assert failed.returncode == 1
    _report(cli, workspace, "blocked")
    for name in ("final-output", "validation"):
        assert _check(cli, workspace, name).returncode == 0

    report = _report(cli, workspace, "passed")
    checks = {receipt["name"]: receipt for receipt in report["checks"]}
    assert checks["iteration-1"]["status"] == "failed"
    assert checks["iteration-1"]["exit_code"] == 7
    assert checks["iteration-1"]["control_clean"] is True
    assert (workspace / "evidence" / "iteration-1.log").is_file()
    assert checks["final-output"]["status"] == "passed"
    assert checks["validation"]["status"] == "passed"


def test_control_tampering_remains_failed_after_restore_and_successful_required_checks(
    cli, source, tmp_path
):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace, "--require", "final-output", "--require", "validation")
    control_readme = workspace / "control" / "README.md"
    original = control_readme.read_text()

    tampered = _check(
        cli,
        workspace,
        "iteration-1",
        "from pathlib import Path; Path('README.md').write_text('Tampered control input')",
    )

    assert tampered.returncode == 1
    receipt = _receipt(workspace, "iteration-1")
    assert receipt["status"] == "failed"
    assert receipt["control_clean"] is False
    _report(cli, workspace, "failed")

    control_readme.write_text(original)
    assert not _git(workspace / "control", "status", "--porcelain").stdout.strip()
    for name in ("final-output", "validation"):
        assert _check(cli, workspace, name).returncode == 0

    report = _report(cli, workspace, "failed")
    assert report["control_clean"] is True
    checks = {receipt["name"]: receipt for receipt in report["checks"]}
    assert checks["iteration-1"]["control_clean"] is False
    assert checks["final-output"]["status"] == "passed"
    assert checks["validation"]["status"] == "passed"


def test_run_evidence_and_report_files_are_owner_only_even_in_existing_workspace(
    cli, source, tmp_path
):
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o755)
    _prepare(cli, source, workspace, "--require", "validation")
    assert _check(cli, workspace, "validation").returncode == 0
    _report(cli, workspace, "passed")

    for relative in (
        "run.json",
        "evidence/validation.log",
        "evidence/validation.json",
        "report.json",
        "report.md",
    ):
        path = workspace / relative
        assert path.stat().st_mode & 0o077 == 0, f"{relative} is not owner-only"
    assert workspace.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("mutation", ["tracked", "untracked", "committed"])
def test_check_refuses_modified_control_before_executing(cli, source, tmp_path, mutation):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    control = workspace / "control"
    if mutation == "untracked":
        (control / "unexpected.txt").write_text("Unexpected input\n")
    else:
        (control / "README.md").write_text("Changed control input\n")
        if mutation == "committed":
            _commit(control, "Unexpected clean control revision")
            assert not _git(control, "status", "--porcelain").stdout.strip()
    marker = tmp_path / "must-not-run"

    result = _check(
        cli,
        workspace,
        "agent-output",
        f"from pathlib import Path; Path({str(marker)!r}).touch()",
    )

    assert result.returncode != 0
    assert not marker.exists()
    _report(cli, workspace, "failed")


@pytest.mark.parametrize("filename", ["README.md", "new-untracked.txt"])
def test_check_fails_when_child_changes_control_even_if_child_exits_zero(
    cli, source, tmp_path, filename
):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)

    result = _check(
        cli,
        workspace,
        "agent-output",
        f"from pathlib import Path; Path({filename!r}).write_text('Modified by child')",
    )

    assert result.returncode == 1
    receipt = _receipt(workspace, "agent-output")
    assert receipt["status"] == "failed"
    assert receipt["exit_code"] == 0
    _report(cli, workspace, "failed")


def test_report_rechecks_control_integrity_after_successful_receipts(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    for name in ("agent-output", "validation"):
        assert _check(cli, workspace, name).returncode == 0
    _report(cli, workspace, "passed")

    (workspace / "control" / "README.md").write_text("Changed after validation\n")

    _report(cli, workspace, "failed")


@pytest.mark.parametrize("mutation", ["tracked", "untracked", "deleted", "committed", "mode"])
def test_report_rejects_target_changes_after_required_checks(cli, source, tmp_path, mutation):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace, "--require", "validation")
    assert _check(cli, workspace, "validation").returncode == 0
    _report(cli, workspace, "passed")
    target = workspace / "target"
    readme = target / "README.md"
    if mutation == "untracked":
        (target / "new.py").write_text("Changed after validation\n")
    elif mutation == "deleted":
        readme.unlink()
    elif mutation == "mode":
        readme.chmod(0o755)
    else:
        readme.write_text("Changed after validation\n")
        if mutation == "committed":
            _commit(target, "Candidate changed after validation")

    report = _report(cli, workspace, "failed")
    assert report["stale_checks"] == ["validation"]
    assert _receipt(workspace, "validation")["status"] == "passed"


@pytest.mark.parametrize("mutation", ["changed", "deleted", "created"])
def test_report_rejects_changed_bound_output_or_input(cli, source, tmp_path, mutation):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace, "--require", "validation")
    artifact = workspace / "output" / "result.json"
    if mutation != "created":
        artifact.write_text('{"fixed": true}')
    assert (
        _check(
            cli, workspace, "validation", "print('ok')", "--bind-path", "output/result.json"
        ).returncode
        == 0
    )
    if mutation == "deleted":
        artifact.unlink()
    else:
        artifact.write_text('{"fixed": false}')

    report = _report(cli, workspace, "failed")
    assert report["stale_checks"] == ["validation"]


def test_bound_directory_detects_nested_input_changes(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace, "--require", "validation")
    artifact = workspace / "inputs" / "job.log"
    artifact.write_text("Original evidence\n")
    assert (
        _check(cli, workspace, "validation", "print('ok')", "--bind-path", "inputs").returncode == 0
    )
    artifact.write_text("Different evidence\n")
    assert _report(cli, workspace, "failed")["stale_checks"] == ["validation"]


def test_validation_rejects_target_changes_even_when_command_succeeds(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace, "--require", "validation")
    result = _check(
        cli,
        workspace,
        "validation",
        "from pathlib import Path; p = Path('README.md'); "
        "assert p.read_text().strip() == 'source'; p.write_text('untested')",
        "--cwd",
        "target",
    )
    assert result.returncode == 1
    assert _receipt(workspace, "validation")["exit_code"] == 0
    _report(cli, workspace, "failed")


def test_check_rejects_output_changed_during_validation(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace, "--require", "validation")
    artifact = workspace / "output" / "result.json"
    artifact.write_text('{"fixed": true}')
    result = _check(
        cli,
        workspace,
        "validation",
        f"from pathlib import Path; Path({str(artifact)!r}).write_text('different')",
        "--bind-path",
        "output/result.json",
    )
    assert result.returncode == 1
    assert _receipt(workspace, "validation")["exit_code"] == 0
    _report(cli, workspace, "failed")


@pytest.mark.parametrize("path", ["../outside", "/outside", "evidence", "run.json"])
def test_check_rejects_unsafe_bind_paths_before_execution(cli, source, tmp_path, path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    marker = tmp_path / "must-not-run"
    result = _check(
        cli,
        workspace,
        "validation",
        f"from pathlib import Path; Path({str(marker)!r}).touch()",
        "--bind-path",
        path,
    )
    assert result.returncode == 1
    assert not marker.exists()


def test_check_rejects_symlinked_bound_directory_before_execution(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    (workspace / "inputs" / "escape").symlink_to(tmp_path, target_is_directory=True)
    marker = tmp_path / "must-not-run"
    result = _check(
        cli,
        workspace,
        "validation",
        f"from pathlib import Path; Path({str(marker)!r}).touch()",
        "--bind-path",
        "inputs",
    )
    assert result.returncode == 1
    assert not marker.exists()


def test_successful_checks_do_not_imply_security_or_deployment_readiness(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace, "--require", "validation")
    assert _check(cli, workspace, "validation").returncode == 0
    report = _report(cli, workspace, "passed")
    assert report["security"]["status"] == "not-assessed"
    assert report["deployment_readiness"] == "not-established"
    assert "not-assessed" in (workspace / "report.md").read_text()


def _security_assessment(workspace, *, severity=None, coverage_status="checked"):
    data = {
        "coverage": {
            area: {"status": coverage_status, "evidence": "findings.md: local review evidence"}
            for area in ("execution", "outputs", "evidence", "integrations")
        },
        "findings": [],
    }
    if severity:
        data["findings"].append(
            {
                "severity": severity,
                "confidence": "confirmed",
                "status": "open",
                "affected": "candidate publication",
                "evidence": "findings.md: unsafe candidate accepted",
                "impact": "An unvalidated artifact could be published",
                "recommendation": "Bind publication to the validated output",
                "regression_check": "Reject a replaced output before publication",
            }
        )
    path = workspace / "security.json"
    path.write_text(json.dumps(data))
    return path


@pytest.mark.parametrize("severity", ["critical", "high"])
def test_security_findings_block_readiness_without_hiding_functional_results(
    cli, source, tmp_path, severity
):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace, "--require", "validation")
    assert _check(cli, workspace, "validation").returncode == 0
    _security_assessment(workspace, severity=severity)
    report = _json(cli("report", "--workspace", workspace, "--security-file", "security.json"))
    assert report["status"] == "passed"
    assert report["security"]["status"] == "blocked"
    assert report["deployment_readiness"] == "blocked"
    assert severity in (workspace / "report.md").read_text()


@pytest.mark.parametrize(
    ("coverage_status", "expected"),
    [("checked", "reviewed"), ("not-assessed", "incomplete"), ("blocked", "blocked")],
)
def test_security_review_preserves_coverage_gaps(cli, source, tmp_path, coverage_status, expected):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace, "--require", "validation")
    assert _check(cli, workspace, "validation").returncode == 0
    _security_assessment(workspace, coverage_status=coverage_status)
    report = _json(cli("report", "--workspace", workspace, "--security-file", "security.json"))
    assert report["security"]["status"] == expected
    assert report["deployment_readiness"] != "ready"


@pytest.mark.parametrize("mutation", ["missing-area", "missing-impact", "unknown-severity"])
def test_report_rejects_incomplete_security_assessments(cli, source, tmp_path, mutation):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    path = _security_assessment(workspace, severity="high")
    data = json.loads(path.read_text())
    if mutation == "missing-area":
        del data["coverage"]["execution"]
    elif mutation == "missing-impact":
        del data["findings"][0]["impact"]
    else:
        data["findings"][0]["severity"] = "safe"
    path.write_text(json.dumps(data))
    assert (
        cli("report", "--workspace", workspace, "--security-file", "security.json").returncode == 1
    )
    assert not (workspace / "report.json").exists()


@pytest.mark.parametrize("path", ["../security.json", "/security.json"])
def test_report_rejects_security_assessment_outside_workspace(cli, source, tmp_path, path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    assert cli("report", "--workspace", workspace, "--security-file", path).returncode == 1


def test_report_redacts_security_assessment_text(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace, "--require", "validation")
    assert _check(cli, workspace, "validation").returncode == 0
    path = _security_assessment(workspace, severity="high")
    data = json.loads(path.read_text())
    data["findings"][0]["evidence"] = "password=synthetic-only-value"
    path.write_text(json.dumps(data))
    result = cli("report", "--workspace", workspace, "--security-file", "security.json")
    assert result.returncode == 0
    for text in (
        result.stdout,
        (workspace / "report.json").read_text(),
        (workspace / "report.md").read_text(),
    ):
        assert "synthetic-only-value" not in text


def test_input_only_preflight_stays_valid_when_the_worker_changes_target(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace, "--require", "preflight", "--require", "validation")
    (workspace / "inputs" / "job.log").write_text("Original failure\n")
    assert (
        _check(
            cli,
            workspace,
            "preflight",
            "print('supported')",
            "--input-only",
            "--bind-path",
            "inputs/job.log",
        ).returncode
        == 0
    )
    (workspace / "target" / "README.md").write_text("Worker-authored candidate\n")
    assert _check(cli, workspace, "validation").returncode == 0
    _report(cli, workspace, "passed")
    (workspace / "inputs" / "job.log").write_text("Different failure\n")
    assert _report(cli, workspace, "failed")["stale_checks"] == ["preflight"]


def test_input_only_check_requires_bound_evidence_before_execution(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    marker = tmp_path / "must-not-run"
    result = _check(
        cli,
        workspace,
        "preflight",
        f"from pathlib import Path; Path({str(marker)!r}).touch()",
        "--input-only",
    )
    assert result.returncode == 1
    assert not marker.exists()


def test_target_snapshot_preserves_whitespace_in_filenames(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace, "--require", "validation")
    artifact = workspace / "target" / " leading name.txt"
    artifact.write_text("Original\n")
    assert _check(cli, workspace, "validation").returncode == 0
    artifact.write_text("Changed\n")
    assert _report(cli, workspace, "failed")["stale_checks"] == ["validation"]


def test_check_rejects_xdg_data_override_before_execution(cli, source, tmp_path):
    workspace = tmp_path / "workspace"
    _prepare(cli, source, workspace)
    marker = tmp_path / "must-not-run"
    result = _check(
        cli,
        workspace,
        "environment",
        f"from pathlib import Path; Path({str(marker)!r}).touch()",
        "--env",
        f"XDG_DATA_HOME={tmp_path}",
    )
    assert result.returncode == 1
    assert not marker.exists()


def _temporary(cli, source, tmp_path):
    result = _json(
        cli(
            "prepare",
            "--repo",
            source,
            "--temporary",
            "--expect",
            "Hand off invalid input without a patch.",
            "--require",
            "schema",
            extra_env={"TMPDIR": str(tmp_path)},
        )
    )
    root = Path(result["workspace"])
    assert result["required_checks"] == ["schema", "outcome"]
    return root


@pytest.mark.parametrize("decision", ["test_bug", "operator_regression", None])
@pytest.mark.parametrize("mode", ["--finish", "--keep-report"])
def test_finish_compares_behavior_and_cleans_scratch_files(cli, source, tmp_path, decision, mode):
    root = _temporary(cli, source, tmp_path)
    assert _check(cli, root, "schema").returncode == 0
    if decision:
        _check(
            cli,
            root,
            "outcome",
            f"print({decision!r})",
            "--expect-output",
            "test_bug",
            "--absent",
            "output/candidate.patch",
        )
    (root / "home/cache").write_text("private data")
    # Links in disposable files must never cause deletion outside the run.
    (root / "inputs/source-link").symlink_to(source, target_is_directory=True)
    result = cli(
        "report",
        "--workspace",
        root,
        mode,
        "--observed",
        "Review requested. token=synthetic-secret",
        "--next-step",
        "Fix the example.",
        extra_env={"TMPDIR": str(tmp_path)},
        helper=root / "skill/scripts/rehearse.py",
    )
    expected = {"test_bug": "passed", "operator_regression": "failed", None: "blocked"}[decision]
    data = _json(result, 0 if expected == "passed" else 1)
    assert data["status"] == expected
    assert (source / "README.md").read_text() == "source\n"
    if mode == "--keep-report":
        report = Path(data["report"])
        assert list(root.parent.iterdir()) == [report]
        assert report.stat().st_mode & 0o077 == 0
        assert report.read_text() == data["summary"]
    else:
        assert not root.parent.exists()
        assert "report" not in data
        assert "Workflow `" not in data["summary"]
        assert "outcome" not in data["summary"]
    assert "synthetic-secret" not in result.stdout
    assert "Fix the example." in data["summary"]
    assert "private data" not in data["summary"]
    assert "evidence/" not in data["summary"]


def test_finish_never_cleans_caller_owned_or_replaced_directories(cli, source, tmp_path):
    root = tmp_path / "fullsend-rehearse-user" / "work"
    _prepare(cli, source, root, "--require", "outcome")
    (root / "user-file").write_text("keep")
    for path in (root, _temporary(cli, source, tmp_path).rename(tmp_path / "moved")):
        result = cli(
            "report",
            "--workspace",
            path,
            "--finish",
            "--observed",
            "Done",
            extra_env={"TMPDIR": str(tmp_path)},
        )
        assert result.returncode == 1
        assert (path / "run.json").exists()
    assert (root / "user-file").read_text() == "keep"


def test_finish_preserves_work_when_summary_cannot_be_saved(cli, source, tmp_path):
    root = _temporary(cli, source, tmp_path)
    report = root.parent / "report.md"
    report.write_text("existing work")
    result = cli(
        "report",
        "--workspace",
        root,
        "--keep-report",
        "--observed",
        "Done",
        extra_env={"TMPDIR": str(tmp_path)},
    )
    assert result.returncode == 1
    assert report.read_text() == "existing work"
    assert (root / "run.json").exists()


def test_handoff_is_stale_if_a_patch_appears_after_the_check(cli, source, tmp_path):
    root = tmp_path / "debug"
    _prepare(cli, source, root, "--require", "outcome")
    assert (
        _check(
            cli, root, "outcome", "print('handoff')", "--absent", "output/candidate.patch"
        ).returncode
        == 0
    )
    (root / "output/candidate.patch").write_text("late patch")
    assert _report(cli, root, "failed")["stale_checks"] == ["outcome"]


def test_finish_surfaces_security_blockers_before_advice(cli, source, tmp_path):
    root = _temporary(cli, source, tmp_path)
    for name in ("schema", "outcome"):
        assert _check(cli, root, name).returncode == 0
    _security_assessment(root, severity="critical")
    data = _json(
        cli(
            "report",
            "--workspace",
            root,
            "--finish",
            "--security-file",
            "security.json",
            "--observed",
            "The agent proposed a fix.",
            "--next-step",
            "Retry the task.",
            extra_env={"TMPDIR": str(tmp_path)},
        )
    )
    assert data["security_status"] == "blocked"
    assert data["summary"].startswith("# Security review blocked")
    assert data["summary"].index("Bind publication") < data["summary"].index("Retry the task.")


def test_finish_needs_an_explanation_before_removing_evidence(cli, source, tmp_path):
    root = _temporary(cli, source, tmp_path)
    result = cli("report", "--workspace", root, "--finish", extra_env={"TMPDIR": str(tmp_path)})
    assert result.returncode == 1
    assert "--observed" in result.stdout
    assert (root / "run.json").is_file()


def test_patch_round_trips_edits_without_touching_source_or_index(cli, source, tmp_path):
    root = tmp_path / "run"
    _prepare(cli, source, root)
    target = root / "target"
    name = "output/run/iteration-1/output/candidate.patch"
    (target / "README.md").write_bytes(b"one\r\ntwo\r\n")
    (target / "new.bin").write_bytes(b"\0\xff")
    (target / "ignored.txt").write_text("private")
    result = _json(cli("patch", "--workspace", root, "--output", name))
    patch = root / name
    assert result["sha256"] == hashlib.sha256(patch.read_bytes()).hexdigest()
    assert patch.stat().st_mode & 0o077 == 0
    assert not _git(target, "diff", "--cached").stdout
    assert not _git(source, "status", "--porcelain").stdout
    clean = tmp_path / "clean"
    _git(source, "clone", "--local", str(source), str(clean))
    _git(clean, "apply", "--index", str(patch))
    for file in ("README.md", "new.bin"):
        assert (clean / file).read_bytes() == (target / file).read_bytes()
    assert not (clean / "ignored.txt").exists()
    (target / "README.md").write_text("another edit")
    assert cli("patch", "--workspace", root, "--output", name).returncode == 1
    assert result["sha256"] == hashlib.sha256(patch.read_bytes()).hexdigest()


def test_patch_rejects_empty_edits_unsafe_destinations_and_changed_head(cli, source, tmp_path):
    root = tmp_path / "run"
    _prepare(cli, source, root)
    name = "output/candidate.patch"

    def capture(path):
        return cli("patch", "--workspace", root, "--output", path)

    assert capture(name).returncode == 1
    (root / "target/README.md").write_text("edit")
    (root / "output/link").symlink_to(source, target_is_directory=True)
    for path in ("control/change", "output/../change", "output/link/change"):
        assert capture(path).returncode == 1
    assert not (source / "change").exists()
    _commit(root / "target", "unexpected commit")
    assert capture(name).returncode == 1
    assert not (root / name).exists()
