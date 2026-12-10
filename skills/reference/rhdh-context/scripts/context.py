#!/usr/bin/env python3
"""Resolve RHDH repositories, tools, and configuration into one JSON document."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.request import urlopen

SKILL_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(SKILL_ROOT))

from rhdh import config  # noqa: E402

RHDH_RAW = "https://raw.githubusercontent.com/redhat-developer/rhdh/{branch}/{path}"
BACKSTAGE_RAW = "https://raw.githubusercontent.com/backstage/backstage/v{version}/{path}"
MANIFESTS = {
    "frontend": "packages/app/package.json",
    "backend": "packages/backend/package.json",
}
CREATE_APP_MANIFEST = "packages/create-app/package.json"
EXACT_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?")
PATCHED_VERSION = re.compile(r"npm%3A([0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?)")


def _pin(data: str | bytes) -> str | None:
    try:
        document = json.loads(data)
    except ValueError:
        return None
    version = document.get("version") if isinstance(document, dict) else None
    return version if isinstance(version, str) and version else None


def _branch(requested_rhdh: str | None) -> str | None:
    """Map a requested RHDH release onto the Git ref that carries its manifests."""
    if requested_rhdh == "next":
        return "main"
    if requested_rhdh and re.fullmatch(r"[0-9]+\.[0-9]+", requested_rhdh):
        return f"release-{requested_rhdh}"
    return None


def _read_ref(rhdh_repo: str | None, branch: str, path: str) -> bytes | None:
    """Read one file from a release ref, preferring a configured clone over HTTP."""
    if rhdh_repo and shutil.which("git"):
        for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
            read = subprocess.run(
                ["git", "-C", str(rhdh_repo), "show", f"{ref}:{path}"],
                capture_output=True,
            )
            if read.returncode == 0 and read.stdout:
                return read.stdout
    try:
        with urlopen(RHDH_RAW.format(branch=branch, path=path), timeout=10) as response:
            return response.read()
    except OSError:
        return None


def _resolve_spec(spec: str) -> tuple[str | None, str | None]:
    """Return the shipping version of one dependency spec, and how it was obtained."""
    if EXACT_VERSION.fullmatch(spec):
        return spec, "manifest"
    patched = PATCHED_VERSION.search(spec)
    if patched:
        return patched.group(1), "patch-spec"
    return None, None


def _create_app_version(backstage: str | None) -> str | None:
    """Read the create-app version published alongside a Backstage release."""
    if not backstage:
        return None
    try:
        with urlopen(
            BACKSTAGE_RAW.format(version=backstage, path=CREATE_APP_MANIFEST),
            timeout=10,
        ) as response:
            return _pin(response.read())
    except OSError:
        return None


def resolve_packages(branch: str, rhdh_repo: str | None) -> dict[str, Any]:
    """Read the `@backstage/*` package versions RHDH ships on one release ref."""
    result: dict[str, Any] = {
        "ref": branch,
        "backstage": None,
        "createApp": None,
        "frontend": {},
        "backend": {},
        "unresolved": [],
        "errors": [],
    }
    for side, path in MANIFESTS.items():
        raw = _read_ref(rhdh_repo, branch, path)
        if raw is None:
            result["errors"].append(f"{path}: not found on {branch}")
            continue
        try:
            document = json.loads(raw)
        except ValueError:
            result["errors"].append(f"{path}: not valid JSON")
            continue
        dependencies = {
            **document.get("dependencies", {}),
            **document.get("devDependencies", {}),
        }
        for name, spec in sorted(dependencies.items()):
            if not name.startswith("@backstage/"):
                continue
            version, origin = _resolve_spec(str(spec))
            if version is None:
                result["unresolved"].append(f"{side}: {name} {spec}")
                continue
            result[side][name] = {
                "spec": spec,
                "version": version,
                "resolvedFrom": origin,
            }
    return result


def resolve_versions(
    project_root: Path, requested_rhdh: str | None, rhdh_repo: str | None
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "targetRhdh": requested_rhdh,
        "targetBackstage": None,
        "source": None,
        "errors": [],
    }
    if not requested_rhdh:
        try:
            pin = _pin((project_root / "backstage.json").read_bytes())
        except OSError:
            return result
        if pin:
            result.update(targetBackstage=pin, source="repository")
        return result

    result["source"] = "user"
    branch = _branch(requested_rhdh)
    if not branch:
        result["errors"].append(f"{requested_rhdh}: expected X.Y or next")
        return result
    result["ref"] = branch

    if rhdh_repo and shutil.which("git"):
        for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
            read = subprocess.run(
                ["git", "-C", str(rhdh_repo), "show", f"{ref}:backstage.json"],
                capture_output=True,
            )
            if read.returncode == 0 and (pin := _pin(read.stdout)):
                result.update(targetBackstage=pin, source=ref)
                return result

    url = f"https://raw.githubusercontent.com/redhat-developer/rhdh/{branch}/backstage.json"
    try:
        with urlopen(url, timeout=5) as response:
            pin = _pin(response.read())
    except OSError:
        result["errors"].append(f"{branch}: backstage.json unreadable in the clone and at {url}")
        return result
    if pin:
        result.update(targetBackstage=pin, source=url)
    else:
        result["errors"].append(f"{branch}: backstage.json carries no version")
    return result


def _tool_status(probe: bool) -> dict[str, str]:
    tools = ("git", "gh", "node", "yarn", "uv", "podman", "docker", "oc")
    if not probe:
        return {tool: "not-probed" for tool in tools}
    return {tool: "installed" if shutil.which(tool) else "missing" for tool in tools}


def build_context(
    project_root: Path,
    probe_tools: bool,
    requested_rhdh: str | None = None,
    with_packages: bool = False,
) -> dict[str, Any]:
    previous_cwd = Path.cwd()
    try:
        os.chdir(project_root)
        info = config.get_config_info()
        repositories = [
            {"name": name, "path": str(Path(value).resolve()) if value else None}
            for name, value in sorted(info["resolved"].items())
        ]
        versions = resolve_versions(project_root, requested_rhdh, info["resolved"].get("rhdh"))
        configuration = {
            "dataDirectory": str(config.get_data_dir().resolve()),
            "projectConfig": str(config.get_project_config_path().resolve()),
            "userConfig": str(config.get_user_config_path().resolve()),
            **versions,
        }
        packages = None
        if with_packages:
            branch = _branch(requested_rhdh)
            if branch is None:
                packages = {
                    "ref": None,
                    "errors": ["--packages needs --target-rhdh in X.Y or next form"],
                }
            else:
                packages = resolve_packages(branch, info["resolved"].get("rhdh"))
                packages["backstage"] = versions["targetBackstage"]
                packages["createApp"] = _create_app_version(versions["targetBackstage"])
    finally:
        os.chdir(previous_cwd)

    context: dict[str, Any] = {
        "repositories": repositories,
        "tools": _tool_status(probe_tools),
        "configuration": configuration,
    }
    if packages is not None:
        context["packages"] = packages
    return context


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Resolve repositories, tools, and configuration into one JSON document."
    )
    parser.add_argument(
        "--project-root", type=Path, default=Path.cwd(), help="Project root to inspect"
    )
    parser.add_argument(
        "--no-tool-probes", action="store_true", help="Skip PATH-based tool discovery"
    )
    parser.add_argument(
        "--target-rhdh",
        help="Explicit target RHDH version; otherwise read backstage.json from the checkout",
    )
    parser.add_argument("--json", action="store_true", help="Emit structured JSON output")
    parser.add_argument(
        "--packages",
        action="store_true",
        help="Also emit the @backstage/* package versions shipped on the target ref",
    )
    args = parser.parse_args(argv)

    try:
        context = build_context(
            args.project_root.resolve(),
            not args.no_tool_probes,
            args.target_rhdh,
            args.packages,
        )
    except (OSError, ValueError) as exc:
        error = {
            "valid": False,
            "errors": [{"code": "CONTEXT_ERROR", "message": str(exc)}],
        }
        json.dump(error, sys.stdout, indent=2 if args.json else None)
        sys.stdout.write("\n")
        return 1

    if args.json or not sys.stdout.isatty():
        json.dump(context, sys.stdout, indent=2 if args.json else None)
        sys.stdout.write("\n")
    else:
        repositories = context["repositories"]
        configured = sum(entry["path"] is not None for entry in repositories)
        versions = context["configuration"]
        print(
            f"RHDH context: {configured} repositories configured; "
            f"target RHDH {versions['targetRhdh']} on Backstage {versions['targetBackstage']} "
            f"({versions['source']})"
        )
        packages = context.get("packages")
        if packages and packages.get("frontend"):
            print(
                f"Packages on {packages['ref']}: {len(packages['frontend'])} frontend, "
                f"{len(packages['backend'])} backend; create-app {packages['createApp']}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
