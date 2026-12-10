"""Path resolution for translations-cli after rhdh-plugins#5815."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
UPLOAD_SUPPORT = ROOT / "skills/release/rhdh-translation-upload/scripts/_support.py"
DEPLOY_SUPPORT = ROOT / "skills/release/rhdh-translation-deploy/scripts/_support.py"


def _load_support(path: Path, module_name: str):
    """Load a skill's _support.py under a unique module name.

    Register under both ``module_name`` and ``_support`` so dataclasses
    (which look up ``sys.modules[cls.__module__]``) and scripts that
    ``import _support`` both resolve during exec.
    """
    prev_named = sys.modules.get(module_name)
    prev_support = sys.modules.get("_support")
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    sys.modules["_support"] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        if prev_support is not None:
            sys.modules["_support"] = prev_support
        else:
            sys.modules.pop("_support", None)
        if prev_named is not None:
            sys.modules[module_name] = prev_named
        else:
            # Keep the named module so later fixtures can re-import cleanly.
            pass
    return mod


@pytest.fixture(params=[UPLOAD_SUPPORT, DEPLOY_SUPPORT], ids=["upload", "deploy"])
def support(request):
    path: Path = request.param
    # Module names must be valid identifiers (no hyphens).
    skill = path.parent.parent.name.replace("-", "_")
    return _load_support(path, f"translation_support_{skill}")


def test_find_translations_cli_resolves_cli_modules_only(support, tmp_path: Path):
    plugins = tmp_path / "rhdh-plugins"
    cli_modules_bin = (
        plugins / "workspaces/cli-modules/packages/translations-cli/bin/translations-cli"
    )
    legacy_bin = plugins / "workspaces/translations/packages/cli/bin/translations-cli"
    cli_modules_bin.parent.mkdir(parents=True)
    cli_modules_bin.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    legacy_bin.parent.mkdir(parents=True)
    legacy_bin.write_text("#!/usr/bin/env node\n", encoding="utf-8")

    found = support.find_translations_cli(plugins)
    assert found == cli_modules_bin


def test_find_translations_cli_ignores_legacy_only(support, tmp_path: Path):
    plugins = tmp_path / "rhdh-plugins"
    legacy_bin = plugins / "workspaces/translations/packages/cli/bin/translations-cli"
    legacy_bin.parent.mkdir(parents=True)
    legacy_bin.write_text("#!/usr/bin/env node\n", encoding="utf-8")

    assert support.find_translations_cli(plugins) is None


def test_find_en_sot_dir_resolves_cli_modules_only(support, tmp_path: Path):
    plugins = tmp_path / "rhdh-plugins"
    rhdh = tmp_path / "rhdh"
    sot = plugins / "workspaces/cli-modules/packages/translations-cli/sot"
    sot.mkdir(parents=True)
    (sot / "rhdh-en.json").write_text("{}", encoding="utf-8")
    legacy = rhdh / "translations"
    legacy.mkdir(parents=True)
    (legacy / "rhdh-de.json").write_text("{}", encoding="utf-8")

    found = support.find_en_sot_dir(rhdh_plugins_repo=plugins)
    assert found == sot


def test_find_en_sot_dir_does_not_fall_back_to_rhdh_translations(support, tmp_path: Path):
    plugins = tmp_path / "rhdh-plugins"
    plugins.mkdir()
    rhdh = tmp_path / "rhdh"
    legacy = rhdh / "translations"
    legacy.mkdir(parents=True)
    (legacy / "rhdh-de.json").write_text("{}", encoding="utf-8")

    # Even if callers still pass rhdh_repo kwargs accidentally, the API
    # must not accept a silent fallback to rhdh/translations/.
    assert support.find_en_sot_dir(rhdh_plugins_repo=plugins) is None
    with pytest.raises(TypeError):
        support.find_en_sot_dir(rhdh_plugins_repo=plugins, rhdh_repo=rhdh)


def test_build_hint_points_at_cli_modules_workspace(support):
    hint = support.TRANSLATIONS_CLI_BUILD_HINT
    assert "workspaces/cli-modules" in hint
    assert "@red-hat-developer-hub/translations-cli" in hint
    assert "workspaces/translations" not in hint
