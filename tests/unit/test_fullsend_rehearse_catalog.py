"""Distribution contract for the standalone local Fullsend rehearsal skill."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def test_fullsend_rehearse_is_model_invoked_without_required_write_capabilities():
    root = Path(__file__).resolve().parents[2]
    catalog = json.loads(
        (root / "skills/meta/setup-rhdh-skills/assets/catalog.json").read_text(encoding="utf-8")
    )
    entries = [entry for entry in catalog["skills"] if entry["name"] == "fullsend-rehearse"]

    assert len(entries) == 1
    entry = entries[0]
    assert entry["category"] == "ci"
    assert entry["invocation"] == "model"
    assert entry["requiresSkills"] == []
    assert entry["optionalSkills"] == ["mutation-gate"]


def test_standalone_skill_copy_runs_with_only_the_standard_library(tmp_path):
    root = Path(__file__).resolve().parents[2]
    installed = tmp_path / "installed" / "fullsend-rehearse"
    shutil.copytree(root / "skills/ci/fullsend-rehearse", installed, symlinks=True)
    assert not any(path.is_symlink() for path in installed.rglob("*"))
    helper = installed / "scripts/rehearse.py"
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    fixture = tmp_path / "workflow"
    (fixture / ".fullsend").mkdir(parents=True)
    (fixture / ".fullsend/config.yaml").write_text("runtime: claude\n", encoding="utf-8")
    env = {key: os.environ[key] for key in ("PATH", "LANG") if key in os.environ}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")

    def git(*args):
        return subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=" + os.devnull,
                "-c",
                "commit.gpgsign=false",
                "-c",
                "user.name=Skill Install Test",
                "-c",
                "user.email=skill-install@example.test",
                "-C",
                str(fixture),
                *args,
            ],
            cwd=unrelated,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    git("init", "--template=")
    git("add", ".fullsend/config.yaml")
    git("commit", "-m", "Add fixture workflow")
    revision = git("rev-parse", "HEAD")
    for args in (
        ["--help"],
        ["inspect", "--repo", str(fixture), "--ref", revision],
    ):
        # -I ignores host Python paths; -S excludes installed third-party packages.
        result = subprocess.run(
            [sys.executable, "-I", "-S", str(helper), *args],
            cwd=unrelated,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        if args[0] == "inspect":
            inspection = json.loads(result.stdout)
            assert inspection["revision"] == revision
            assert inspection["files"] == [".fullsend/config.yaml"]
            assert inspection["dirty"] is False
