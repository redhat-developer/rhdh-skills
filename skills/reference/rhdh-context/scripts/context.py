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


def _pin(data: str | bytes) -> str | None:
    try:
        document = json.loads(data)
    except ValueError:
        return None
    version = document.get("version") if isinstance(document, dict) else None
    return version if isinstance(version, str) and version else None


def resolve_versions(
    project_root: Path, requested_rhdh: str | None, rhdh_repo: str | None
) -> dict[str, Any]:
    result = {"targetRhdh": requested_rhdh, "targetBackstage": None, "source": None}
    if not requested_rhdh:
        try:
            pin = _pin((project_root / "backstage.json").read_bytes())
        except OSError:
            return result
        if pin:
            result.update(targetBackstage=pin, source="repository")
        return result

    result["source"] = "user"
    if requested_rhdh == "next":
        branch = "main"
    elif re.fullmatch(r"[0-9]+\.[0-9]+", requested_rhdh):
        branch = f"release-{requested_rhdh}"
    else:
        return result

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
        return result
    if pin:
        result.update(targetBackstage=pin, source=url)
    return result


def _tool_status(probe: bool) -> dict[str, str]:
    tools = ("git", "gh", "node", "yarn", "uv", "podman", "docker", "oc")
    if not probe:
        return {tool: "not-probed" for tool in tools}
    return {tool: "installed" if shutil.which(tool) else "missing" for tool in tools}


def build_context(
    project_root: Path, probe_tools: bool, requested_rhdh: str | None = None
) -> dict[str, Any]:
    previous_cwd = Path.cwd()
    try:
        os.chdir(project_root)
        info = config.get_config_info()
        repositories = [
            {"name": name, "path": str(Path(value).resolve()) if value else None}
            for name, value in sorted(info["resolved"].items())
        ]
        configuration = {
            "dataDirectory": str(config.get_data_dir().resolve()),
            "projectConfig": str(config.get_project_config_path().resolve()),
            "userConfig": str(config.get_user_config_path().resolve()),
            **resolve_versions(project_root, requested_rhdh, info["resolved"].get("rhdh")),
        }
    finally:
        os.chdir(previous_cwd)

    return {
        "repositories": repositories,
        "tools": _tool_status(probe_tools),
        "configuration": configuration,
    }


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
    args = parser.parse_args(argv)

    try:
        context = build_context(
            args.project_root.resolve(), not args.no_tool_probes, args.target_rhdh
        )
    except (OSError, ValueError) as exc:
        error = {"valid": False, "errors": [{"code": "CONTEXT_ERROR", "message": str(exc)}]}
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
