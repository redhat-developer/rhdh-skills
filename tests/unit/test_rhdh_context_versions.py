"""Tests for the RHDH context version and package resolution."""

from __future__ import annotations

import io
import json
import sys
import urllib.error
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = PROJECT_ROOT / "skills" / "reference" / "rhdh-context" / "scripts" / "context.py"
sys.path.insert(0, str(SCRIPT_PATH.parent))

import context as context_script  # noqa: E402


def _payload(version: str | None) -> io.BytesIO:
    document = {} if version is None else {"version": version}
    return io.BytesIO(json.dumps(document).encode())


def _responder(mapping: dict[str, io.BytesIO | None]):
    """Serve canned bodies by URL, raising 404 for anything unmapped."""

    def opener(url: str, timeout: float = 5):
        body = mapping.get(url)
        if body is None:
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
        return body

    return opener


def test_checkout_pin_leaves_rhdh_unset(tmp_path):
    (tmp_path / "backstage.json").write_text('{"version": "1.54.9"}', encoding="utf-8")

    resolved = context_script.resolve_versions(tmp_path, None, None)

    assert resolved["targetBackstage"] == "1.54.9"
    assert resolved["targetRhdh"] is None
    assert resolved["source"] == "repository"
    assert resolved["errors"] == []


def test_absent_pin_is_not_guessed(tmp_path):
    resolved = context_script.resolve_versions(tmp_path, None, None)

    assert resolved["targetBackstage"] is None
    assert resolved["source"] is None


def test_explicit_target_reads_the_release_ref(tmp_path):
    url = "https://raw.githubusercontent.com/redhat-developer/rhdh/release-2.1/backstage.json"
    with patch.object(context_script, "urlopen", _responder({url: _payload("1.54.9")})):
        resolved = context_script.resolve_versions(tmp_path, "2.1", None)

    assert resolved["targetRhdh"] == "2.1"
    assert resolved["targetBackstage"] == "1.54.9"
    assert resolved["ref"] == "release-2.1"
    assert resolved["source"] == url
    assert resolved["errors"] == []


def test_next_targets_main(tmp_path):
    url = "https://raw.githubusercontent.com/redhat-developer/rhdh/main/backstage.json"
    with patch.object(context_script, "urlopen", _responder({url: _payload("1.57.1")})):
        resolved = context_script.resolve_versions(tmp_path, "next", None)

    assert resolved["ref"] == "main"
    assert resolved["targetBackstage"] == "1.57.1"


def test_unresolvable_ref_is_reported_not_invented(tmp_path):
    with patch.object(context_script, "urlopen", _responder({})):
        resolved = context_script.resolve_versions(tmp_path, "2.2", None)

    assert resolved["targetBackstage"] is None
    assert resolved["ref"] == "release-2.2"
    assert "release-2.2" in resolved["errors"][0]


def test_unpinned_backstage_json_is_reported(tmp_path):
    url = "https://raw.githubusercontent.com/redhat-developer/rhdh/release-2.1/backstage.json"
    with patch.object(context_script, "urlopen", _responder({url: _payload(None)})):
        resolved = context_script.resolve_versions(tmp_path, "2.1", None)

    assert resolved["targetBackstage"] is None
    assert "carries no version" in resolved["errors"][0]


def test_malformed_target_is_rejected_without_a_ref(tmp_path):
    resolved = context_script.resolve_versions(tmp_path, "2.1.3", None)

    assert resolved["targetBackstage"] is None
    assert "ref" not in resolved
    assert "expected X.Y or next" in resolved["errors"][0]


def test_clone_is_preferred_over_http(tmp_path):
    clone = tmp_path / "rhdh"
    clone.mkdir()
    (tmp_path / "backstage.json").write_text('{"version": "9.9.9"}', encoding="utf-8")

    completed = type(
        "Completed", (), {"returncode": 0, "stdout": b'{"version": "1.54.9"}', "stderr": b""}
    )()
    with (
        patch.object(context_script.shutil, "which", return_value="/usr/bin/git"),
        patch.object(context_script.subprocess, "run", return_value=completed),
        patch.object(context_script, "urlopen", side_effect=AssertionError("HTTP not expected")),
    ):
        resolved = context_script.resolve_versions(tmp_path, "2.1", str(clone))

    assert resolved["targetBackstage"] == "1.54.9"
    assert resolved["source"] == "refs/remotes/origin/release-2.1"


def test_packages_resolve_patch_specs_to_versions():
    manifests = {
        "packages/app/package.json": {
            "dependencies": {
                "@backstage/catalog-model": "1.10.0",
                "@backstage/core-components": (
                    "patch:@backstage/core-components@npm%3A0.18.13#~/.yarn/patches/p.patch"
                ),
                "react": "18.0.0",
            }
        },
        "packages/backend/package.json": {
            "dependencies": {"@backstage/backend-plugin-api": "1.10.0"},
            "devDependencies": {"@backstage/cli": "0.36.5"},
        },
    }

    def read(_repo, _branch, path):
        return json.dumps(manifests[path]).encode()

    with patch.object(context_script, "_read_ref", read):
        packages = context_script.resolve_packages("release-2.1", None)

    assert packages["errors"] == []
    assert packages["unresolved"] == []
    assert packages["frontend"]["@backstage/catalog-model"]["version"] == "1.10.0"
    assert packages["frontend"]["@backstage/catalog-model"]["resolvedFrom"] == "manifest"
    assert packages["frontend"]["@backstage/core-components"]["version"] == "0.18.13"
    assert packages["frontend"]["@backstage/core-components"]["resolvedFrom"] == "patch-spec"
    assert "react" not in packages["frontend"]
    assert packages["backend"]["@backstage/cli"]["version"] == "0.36.5"


def test_packages_report_a_missing_manifest():
    with patch.object(context_script, "_read_ref", return_value=None):
        packages = context_script.resolve_packages("release-9.9", None)

    assert packages["frontend"] == {}
    assert packages["backend"] == {}
    assert len(packages["errors"]) == 2
    assert all("release-9.9" in error for error in packages["errors"])


def test_unresolvable_spec_is_listed_not_guessed():
    manifest = {"dependencies": {"@backstage/catalog-model": "^1.10.0"}}

    def read(_repo, _branch, path):
        return json.dumps(manifest).encode() if path == "packages/app/package.json" else None

    with patch.object(context_script, "_read_ref", read):
        packages = context_script.resolve_packages("release-2.1", None)

    assert packages["frontend"] == {}
    assert packages["unresolved"] == ["frontend: @backstage/catalog-model ^1.10.0"]


def test_packages_need_an_explicit_target(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with patch.object(context_script.config, "get_config_info", return_value={"resolved": {}}):
        context = context_script.build_context(tmp_path, False, None, True)

    assert context["packages"]["ref"] is None
    assert "needs --target-rhdh" in context["packages"]["errors"][0]


def test_packages_are_absent_unless_requested(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with patch.object(context_script.config, "get_config_info", return_value={"resolved": {}}):
        context = context_script.build_context(tmp_path, False, None)

    assert "packages" not in context
    assert "errors" in context["configuration"]
