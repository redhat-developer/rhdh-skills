#!/usr/bin/env python3
"""Keep local Fullsend rehearsal checkouts and command evidence separate from source."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

SLUG = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}\Z")
SECRET = re.compile(
    r"(?:^|_)(?:TOKEN|SECRET|PASSWORD|CREDENTIALS?|AUTH(?:ORIZATION)?|PRIVATE_?KEY|API_?KEY|ACCESS_?KEY)(?:_|$)",
    re.I,
)
BASE_ENV = ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR", "TMPDIR", "TEMP", "TMP")
RUNNING_HELPER_DIGEST = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(root):
    source = Path(__file__).resolve().parents[1]
    if any(path.is_symlink() for path in source.rglob("*")):
        raise ValueError("installed skill contains symlinks; use a standalone skill copy")
    destination = root / "skill"
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for path in [destination, *destination.rglob("*")]:
        os.chmod(path, 0o700 if path.is_dir() else 0o600 | (path.stat().st_mode & 0o100))
    if digest(destination / "scripts" / "rehearse.py") != RUNNING_HELPER_DIGEST:
        raise ValueError("installed helper changed during preparation; start a fresh rehearsal")
    return {
        path.relative_to(destination).as_posix(): digest(path)
        for path in sorted(destination.rglob("*"))
        if path.is_file()
    }


def redact(text):
    text = re.sub(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
        "[REDACTED PRIVATE KEY]",
        text,
        flags=re.S,
    )
    text = re.sub(r"(?i)\b(?:Bearer|Basic)\s+[^\s\"',;]+", "[REDACTED AUTH]", text)
    text = re.sub(
        r"\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|ATATT[A-Za-z0-9_-]+)\b",
        "[REDACTED TOKEN]",
        text,
    )
    text = re.sub(
        r"(?i)([\w-]*(?:token|password|secret|api[_-]?key)[\w-]*[\"']?\s*[:=]\s*)"
        r"(?:\"[^\"]*\"|'[^']*'|[^\s,;}]+)",
        r"\1[REDACTED]",
        text,
    )
    return re.sub(r"(https?://)[^/@\s]+:[^/@\s]+@", r"\1[REDACTED]@", text)


def private_write(path, text):
    if path.is_symlink():
        raise ValueError(f"refusing symlink output: {path.name}")
    # Open with owner-only permissions even before the first byte is written.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        os.chmod(path, 0o600)
        stream.write(text)


def write_json(path, data):
    private_write(path, json.dumps(data, indent=2) + "\n")


def git(repo, *args, strip=True, index=None):
    env = {key: os.environ[key] for key in BASE_ENV if key in os.environ}
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    result = subprocess.run(
        ["git", "-c", "core.hooksPath=" + os.devnull, "-C", str(repo), *args],
        text=True,
        capture_output=True,
        env=env,
        shell=False,
        check=False,
    )
    if result.returncode:
        raise ValueError("git command failed: " + redact(result.stderr.strip()))
    return result.stdout.strip() if strip else result.stdout


def relative_path(value):
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "\\" in value or not path.parts:
        raise ValueError("expected a repository-relative path")
    return path.as_posix()


def inspect(repo, ref, fullsend_dir):
    repo = Path(git(Path(repo).resolve(), "rev-parse", "--show-toplevel"))
    revision = git(repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    prefix = relative_path(fullsend_dir).rstrip("/") + "/"
    files, unsupported = [], []
    for row in git(repo, "ls-tree", "-r", revision).splitlines():
        info, path = row.split("\t", 1)
        if path.startswith(prefix):
            (files if info.startswith(("100644 ", "100755 ")) else unsupported).append(path)
        elif path.startswith(".github/workflows/") and info.startswith(("100644 ", "100755 ")):
            if "fullsend" in git(repo, "show", f"{revision}:{path}").lower():
                files.append(path)
    if not any(path.startswith(prefix) for path in files):
        raise ValueError(
            "no tracked Fullsend files found; inspect the workflow's fullsend-dir input"
        )
    return {
        "repository": str(repo),
        "revision": revision,
        "dirty": bool(git(repo, "status", "--porcelain")),
        "fullsend_dir": prefix[:-1],
        "files": files,
        "unsupported_files": unsupported,
    }


def clone(repo, revision, destination):
    # No worktree link, shared object database, remotes, or source checkout changes.
    git(repo, "clone", "--no-local", "--no-checkout", "--", str(repo), str(destination))
    # PR heads fetched only into FETCH_HEAD are not advertised clone refs.
    git(destination, "fetch", "--no-tags", "--", str(repo), revision)
    git(destination, "checkout", "--detach", revision)
    for remote in git(destination, "remote").splitlines():
        git(destination, "remote", "remove", remote)


def prepare(args):
    info = inspect(args.repo, args.ref, args.fullsend_dir)
    if info["unsupported_files"]:
        raise ValueError(
            "Fullsend tree contains symlinks or submodules; review them before rehearsal"
        )
    source = Path(info["repository"])
    target_source = Path(args.target_repo).resolve() if args.target_repo else source
    target_revision = git(
        target_source,
        "rev-parse",
        "--verify",
        "--end-of-options",
        f"{args.target_ref or args.ref}^{{commit}}",
    )
    required = args.require or ["agent-output", "validation"]
    if args.expect and "outcome" not in required:
        required.append("outcome")
    if len(set(required)) != len(required) or any(not SLUG.fullmatch(name) for name in required):
        raise ValueError("required check names must be unique slugs")
    if args.temporary and not (args.expect or "").strip():
        raise ValueError("describe the expected behavior with --expect before running")
    root = (
        Path(tempfile.mkdtemp(prefix="fullsend-rehearse-")) / "work"
        if args.temporary
        else Path(args.workspace).absolute()
    )
    try:
        return prepare_workspace(root, args, info, source, target_source, target_revision, required)
    except Exception:
        if args.temporary and shutil.rmtree.avoids_symlink_attacks:
            shutil.rmtree(root.parent)
        raise


def prepare_workspace(root, args, info, source, target_source, target_revision, required):
    if root.is_symlink():
        raise ValueError("workspace must not be a symlink")
    root = root.resolve()
    skill_source = Path(__file__).resolve().parents[1]
    if any(root == repo or repo in root.parents for repo in (source, target_source, skill_source)):
        raise ValueError("workspace must be outside source repositories and the installed skill")
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError("workspace is not empty; resume it or choose a fresh directory")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    for directory in ("evidence", "home", "inputs", "output"):
        (root / directory).mkdir(mode=0o700)
    skill_files = snapshot(root)
    clone(source, info["revision"], root / "control")
    clone(target_source, target_revision, root / "target")
    state = {
        "expected": redact(args.expect or ""),
        "temporary": str(root) if args.temporary else None,
        "control_revision": info["revision"],
        "target_revision": target_revision,
        "source_repository": str(source),
        "target_repository": str(target_source),
        "source_dirty": info["dirty"],
        "fullsend_dir": info["fullsend_dir"],
        "files": info["files"],
        "required_checks": required,
        "runner": args.runner,
        "helper": "skill/scripts/rehearse.py",
        "skill_files": skill_files,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    write_json(root / "run.json", state)
    return dict(state, workspace=str(root))


def load(workspace):
    root = Path(workspace).absolute()
    if root.is_symlink():
        raise ValueError("workspace must not be a symlink")
    root = root.resolve()
    for name in ("run.json", "evidence", "control", "target", "home", "skill"):
        if (root / name).is_symlink():
            raise ValueError(f"unexpected workspace symlink: {name}")
    state = json.loads((root / "run.json").read_text(encoding="utf-8"))
    for name, expected in state.get("skill_files", {}).items():
        path = root / "skill" / relative_path(name)
        if (
            path.is_symlink()
            or root / "skill" not in path.resolve().parents
            or not path.is_file()
            or digest(path) != expected
        ):
            raise ValueError("skill snapshot changed; start a fresh rehearsal")
    expected_helper = state.get("skill_files", {}).get("scripts/rehearse.py")
    if expected_helper and digest(Path(__file__).resolve()) != expected_helper:
        raise ValueError(
            "helper version changed; use the workspace's frozen skill/scripts/rehearse.py"
        )
    return root, state


def integrity(root, state):
    return git(root / "control", "rev-parse", "HEAD") == state["control_revision"] and not git(
        root / "control", "status", "--porcelain"
    )


def file_identity(path):
    if path.is_symlink():
        return {"kind": "symlink", "destination": os.readlink(path)}
    if not path.exists():
        return {"kind": "missing"}
    mode = path.stat().st_mode
    if stat.S_ISDIR(mode):
        return {"kind": "directory"}
    if not stat.S_ISREG(mode):
        raise ValueError("artifact is not a regular file or directory")
    return {"kind": "file", "sha256": digest(path), "executable": bool(mode & 0o111)}


def content_digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def target_snapshot(root):
    target = root / "target"
    names = git(target, "ls-files", "--cached", "--others", "--exclude-standard", "-z", strip=False)
    files = {}
    for name in sorted(set(names.split("\0")) - {""}):
        path = target / name
        if any(parent.is_symlink() for parent in path.parents if parent != target):
            raise ValueError("target has a symlinked parent directory")
        files[name] = file_identity(path)
    return content_digest({"head": git(target, "rev-parse", "HEAD"), "files": files})


def workspace_path(root, name):
    path = root / relative_path(name)
    if root not in path.parents or any(
        part.is_symlink() for part in (path, *path.parents) if part != root
    ):
        raise ValueError("artifact path must stay inside the workspace without symlinks")
    return path


def patch(args):
    root, state = load(args.workspace)
    target = root / "target"
    base = state["target_revision"]
    if not integrity(root, state) or git(target, "rev-parse", "HEAD") != base:
        raise ValueError("control or target revision changed")
    path = workspace_path(root, args.output)
    if root / "output" not in path.parents:
        raise ValueError("patch must be inside output/")
    # Use a private index so new files are included without staging the worker's edits.
    with tempfile.TemporaryDirectory(dir=root) as scratch:
        index = Path(scratch) / "index"
        candidate = Path(scratch) / "candidate.patch"
        git(target, "read-tree", base, index=index)
        git(target, "add", "-A", index=index)
        git(
            target,
            "diff",
            "--cached",
            "--binary",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            f"--output={candidate}",
            base,
            index=index,
        )
        if not candidate.stat().st_size:
            raise ValueError("no edits to capture")
        git(target, "read-tree", base, index=index)
        git(target, "apply", "--cached", "--check", "--", str(candidate), index=index)
        path.parent.mkdir(parents=True, exist_ok=True)
        candidate.chmod(0o600)
        os.link(candidate, path)  # Never overwrite output from another attempt.
    return {"patch": str(path), "sha256": digest(path)}


def bound_snapshot(root, names):
    result = {}
    for name in names:
        path = workspace_path(root, name)
        if path.relative_to(root).parts[0] in {
            "evidence",
            "home",
            "skill",
            "run.json",
            "report.json",
            "report.md",
        }:
            raise ValueError("bind paths must not include controller state or report outputs")
        entries = {".": file_identity(path)}
        if path.is_dir():
            for child in sorted(path.rglob("*")):
                if child.is_symlink():
                    raise ValueError("bound directories must not contain symlinks")
                entries[child.relative_to(path).as_posix()] = file_identity(child)
        result[name] = content_digest(entries)
    return result


def receipt_path(root, name):
    if not SLUG.fullmatch(name):
        raise ValueError("check name must be a slug, not a path")
    receipt = root / "evidence" / f"{name}.json"
    if receipt.exists() or receipt.is_symlink() or (root / "evidence" / f"{name}.log").exists():
        raise ValueError("check already recorded; use a new name for a retry")
    return receipt


def check_env(root, entries):
    # Checks, unlike the coding agent, do not need model-provider credentials.
    env = {key: os.environ[key] for key in BASE_ENV if key in os.environ}
    env.update(
        HOME=str(root / "home"),
        USERPROFILE=str(root / "home"),
        XDG_CONFIG_HOME=str(root / "home" / ".config"),
        XDG_CACHE_HOME=str(root / "home" / ".cache"),
        XDG_DATA_HOME=str(root / "home" / ".local" / "share"),
        XDG_STATE_HOME=str(root / "home" / ".state"),
        GIT_TERMINAL_PROMPT="0",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        PYTHONDONTWRITEBYTECODE="1",
        NO_COLOR="1",
    )
    reserved = set(env) - {"LANG", "LC_ALL"}
    for entry in entries:
        key, sep, value = entry.partition("=")
        if (
            not sep
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key)
            or SECRET.search(key)
            or key in reserved
            or key.startswith(("GIT_", "PYTHON", "LD_", "DYLD_", "BASH_"))
        ):
            raise ValueError("--env accepts only non-secret workflow inputs, not runtime overrides")
        env[key] = value
    return env


def execute(command, cwd, env, timeout):
    with subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=os.name == "posix",
        shell=False,
    ) as process:
        timed_out = False
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
            output, _ = process.communicate()
        return process.returncode, timed_out, output


def check(args):
    root, state = load(args.workspace)
    receipt_destination = receipt_path(root, args.name)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or args.timeout <= 0:
        raise ValueError("provide a command after -- and a positive timeout")
    env = check_env(root, args.env)
    cwd = (root / relative_path(args.cwd)).resolve()
    if root not in cwd.parents or not cwd.is_dir():
        raise ValueError("check cwd must be an existing directory inside the workspace")
    absent = []
    for name in args.absent:
        absent_path = root / relative_path(name)
        if root not in absent_path.resolve().parents:
            raise ValueError("absent paths must stay inside the workspace")
        if absent_path.resolve() in {
            receipt_destination.resolve(),
            (root / "evidence" / f"{args.name}.log").resolve(),
        }:
            raise ValueError("absent paths must not name the helper's own evidence outputs")
        absent.append((name, absent_path))
    if not integrity(root, state):
        raise ValueError("trusted control checkout changed; start a fresh rehearsal")
    if args.input_only and not args.bind_path:
        raise ValueError("input-only checks require --bind-path for all their evidence")
    target_before = None if args.input_only else target_snapshot(root)
    bound_before = bound_snapshot(root, args.bind_path)
    try:
        code, timed_out, output = execute(command, cwd, env, args.timeout)
        status = "passed" if code == args.expect_exit and not timed_out else "failed"
    except OSError as exc:
        code, timed_out, output, status = None, False, str(exc), "blocked"
    errors = []
    try:
        target_after = None if args.input_only else target_snapshot(root)
        bound_after = bound_snapshot(root, args.bind_path)
        if target_after != target_before:
            errors.append("target changed during validation")
        if bound_after != bound_before:
            errors.append("bound input/output changed during validation")
    except (OSError, ValueError) as exc:
        target_after, bound_after = None, None
        errors.append("could not verify artifacts after command: " + str(exc))
    if code is not None and code != args.expect_exit:
        errors.append(f"expected exit {args.expect_exit}, got {code}")
    for expected in args.expect_output:
        if expected not in output:
            errors.append("expected output literal was not present: " + expected)
    for name, absent_path in absent:
        if absent_path.exists() or absent_path.is_symlink():
            errors.append("expected absent path exists: " + name)
    if errors:
        output += "\nAssertion failures:\n" + "\n".join(errors) + "\n"
        if status != "blocked":
            status = "failed"
    control_clean = integrity(root, state)
    if not control_clean:
        output += "\nTrusted control checkout changed during the check.\n"
        status = "failed"
    log = root / "evidence" / f"{args.name}.log"
    private_write(log, redact(output))
    receipt = {
        "name": args.name,
        "status": status,
        "exit_code": code,
        "expected_exit": args.expect_exit,
        "expected_output": [redact(value) for value in args.expect_output],
        "absent_paths": args.absent,
        "assertion_errors": [redact(error) for error in errors],
        "timed_out": timed_out,
        "command": [redact(arg) for arg in command],
        "environment_inputs": {
            entry.split("=", 1)[0]: redact(entry.split("=", 1)[1]) for entry in args.env
        },
        "cwd": args.cwd,
        "control_clean": control_clean,
        "target_before": target_before,
        "target_after": target_after,
        "target_bound": not args.input_only,
        "bound_paths": bound_after,
        "log": str(log.relative_to(root)),
    }
    write_json(receipt_destination, receipt)
    return receipt


def note(args):
    root, _ = load(args.workspace)
    path = receipt_path(root, args.name)
    receipt = {"name": args.name, "status": args.status, "reason": redact(args.reason)}
    write_json(path, receipt)
    return receipt


def security_assessment(root, name):
    if not name:
        return {"status": "not-assessed", "coverage": {}, "findings": []}
    path = workspace_path(root, name)
    data = json.loads(path.read_text(encoding="utf-8"))
    areas = {"execution", "outputs", "evidence", "integrations"}
    if not isinstance(data, dict) or not isinstance(data.get("coverage"), dict):
        raise ValueError("security assessment requires coverage and findings")
    if set(data["coverage"]) != areas or not isinstance(data.get("findings"), list):
        raise ValueError("security assessment must cover all four areas and list findings")
    for area in data["coverage"].values():
        if (
            not isinstance(area, dict)
            or area.get("status") not in {"checked", "blocked", "not-assessed"}
            or not isinstance(area.get("evidence"), str)
            or not area["evidence"].strip()
        ):
            raise ValueError("each security area needs a valid status and evidence or gap reason")
    required = {
        "severity",
        "confidence",
        "status",
        "affected",
        "evidence",
        "impact",
        "recommendation",
        "regression_check",
    }
    for finding in data["findings"]:
        if (
            not isinstance(finding, dict)
            or any(
                not isinstance(finding.get(key), str) or not finding[key].strip()
                for key in required
            )
            or finding["severity"] not in {"critical", "high", "medium", "low", "info"}
            or finding["confidence"] not in {"confirmed", "suspected"}
            or finding["status"] not in {"open", "resolved"}
        ):
            raise ValueError("security finding has missing or invalid fields")
    blocked = any(area["status"] == "blocked" for area in data["coverage"].values()) or any(
        finding["status"] == "open" and finding["severity"] in {"critical", "high"}
        for finding in data["findings"]
    )
    incomplete = any(area["status"] == "not-assessed" for area in data["coverage"].values())
    data.update(
        status="blocked" if blocked else "incomplete" if incomplete else "reviewed",
        source=name,
        sha256=digest(path),
    )

    # Redact individual strings so JSON syntax and field types are preserved.
    def clean(value):
        if isinstance(value, str):
            return redact(value)
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, dict):
            return {redact(key): clean(item) for key, item in value.items()}
        return value

    return clean(data)


def report(args):
    root, state = load(args.workspace)
    receipts = []
    for path in sorted((root / "evidence").glob("*.json")):
        if path.is_symlink():
            raise ValueError("unexpected evidence symlink")
        receipts.append(json.loads(path.read_text(encoding="utf-8")))
    by_name = {item["name"]: item for item in receipts}
    missing = [name for name in state["required_checks"] if name not in by_name]
    stale = []
    for name in state["required_checks"]:
        item = by_name.get(name)
        if not item or item["status"] != "passed":
            continue
        try:
            current_target = None if item.get("target_bound") is False else target_snapshot(root)
            current_bound = bound_snapshot(root, item.get("bound_paths") or {})
            still_absent = all(
                not os.path.lexists(workspace_path(root, name))
                for name in item.get("absent_paths", [])
            )
            matches = (
                still_absent
                and item.get("target_after") == current_target
                and item.get("bound_paths") == current_bound
            )
        except (OSError, ValueError):
            matches = False
        if not matches:
            stale.append(name)
    security = security_assessment(root, args.security_file)
    clean = integrity(root, state)
    if (
        not clean
        or stale
        or any(item.get("control_clean") is False for item in receipts)
        or any(by_name.get(name, {}).get("status") == "failed" for name in state["required_checks"])
    ):
        status = "failed"
    elif missing or any(by_name[name]["status"] != "passed" for name in state["required_checks"]):
        status = "blocked"
    else:
        status = "passed"
    result = dict(
        state,
        status=status,
        control_clean=clean,
        missing_checks=missing,
        stale_checks=stale,
        checks=receipts,
        security=security,
        deployment_readiness="blocked" if security["status"] == "blocked" else "not-established",
    )
    result["observed"] = redact(args.observed or "")
    result["next_step"] = redact(args.next_step or "")
    summary = render_summary(result, concise=args.finish)
    if args.finish or args.keep_report:
        if not result["observed"].strip():
            raise ValueError("describe what happened with --observed before cleanup")
        finish(root, state, summary if args.keep_report else None)
        response = {
            "status": status,
            "security_status": security["status"],
            "summary": summary,
        }
        if args.keep_report:
            response["report"] = str(root.parent / "report.md")
        return response
    write_json(root / "report.json", result)
    private_write(root / "report.md", summary)
    return result


def render_summary(result, *, concise=False):
    security = result["security"]
    verdict = {
        "passed": "Worked as expected locally" if result.get("expected") else "Local checks passed",
        "failed": "Local checks failed",
        "blocked": "Could not verify the result",
    }[result["status"]]
    if security["status"] == "blocked":
        verdict = "Security review blocked" + " · " + verdict
    lines = [f"# {verdict}", ""]
    for label, key in (("Expected", "expected"), ("Observed", "observed")):
        if result.get(key) and not (concise and key == "expected"):
            lines.append(f"**{label}**  " + " ".join(result[key].split()) + "\n")
    checks = {item["name"]: item for item in result["checks"]}
    problems = []
    if not result["control_clean"] or any(c.get("control_clean") is False for c in checks.values()):
        problems.append("The workflow checkout changed. Start a fresh run.")
    if concise and result["stale_checks"]:
        problems.append("The evidence changed. Run the checks again.")
    if not concise:
        for name in result["required_checks"]:
            status = checks.get(name, {}).get("status", "missing")
            if name in result["stale_checks"]:
                problems.append(f"{name} needs a new run because the evidence changed.")
            elif status != "passed":
                problems.append(f"{name} ({status})")
    if problems:
        lines.extend(["**Needs attention**  " + ", ".join(problems), ""])
    order = ("critical", "high", "medium", "low", "info")
    issues = sorted(
        (f for f in security["findings"] if f["status"] == "open"),
        key=lambda f: order.index(f["severity"]),
    )
    actions = [f"({f['severity']}) {f['affected']} — {f['recommendation']}" for f in issues]
    if result["next_step"]:
        actions.append(" ".join(result["next_step"].split()))
    if actions:
        lines.extend(["## What to do next", "", *["- " + a for a in actions], ""])
    labels = {
        "execution": "worker isolation",
        "integrations": "hosted services",
        "outputs": "output safety",
        "evidence": "input and result integrity",
    }
    gaps = [
        labels[area] for area, item in security["coverage"].items() if item["status"] != "checked"
    ]
    if any(c["status"] == "simulated" for c in checks.values()):
        gaps.append("simulated steps")
    if security["status"] == "not-assessed":
        gaps.append("security")
    if gaps:
        lines.extend(["**Not verified here**  " + ", ".join(gaps), ""])
    if concise:
        return "\n".join(lines).rstrip() + "\n"
    lines.extend(
        [
            f"Workflow `{result['control_revision'][:8]}` · Target `{result['target_revision'][:8]}` · {redact(result['runner'])}",
            "",
            f"Security review ({security['status']}). A local run cannot confirm deployment readiness.",
        ]
    )
    return "\n".join(lines) + "\n"


def finish(root, state, summary):
    # Only dispose of the private scratch directory this helper allocated.
    # A caller-supplied workspace may contain work the user wants to keep.
    if (
        state.get("temporary") != str(root)
        or root.name != "work"
        or root.parent.parent != Path(tempfile.gettempdir()).resolve()
        or not root.parent.name.startswith("fullsend-rehearse-")
        or not shutil.rmtree.avoids_symlink_attacks
    ):
        raise ValueError("cannot clean this workspace safely; use report without --finish")
    if summary is not None:
        path = root.parent / "report.md"
        with path.open("x", encoding="utf-8") as stream:
            os.chmod(path, 0o600)
            stream.write(summary)
    shutil.rmtree(root)
    if summary is None:
        root.parent.rmdir()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("inspect", "prepare"):
        cmd = sub.add_parser(
            name,
            help="Inspect committed Fullsend files"
            if name == "inspect"
            else "Prepare fresh detached checkouts",
        )
        cmd.add_argument("--repo", required=True)
        cmd.add_argument(
            "--ref",
            default="HEAD",
            help="Committed local revision; never checks out or fetches the source",
        )
        cmd.add_argument(
            "--fullsend-dir",
            default=".fullsend",
            help="Tracked Fullsend config directory from the workflow",
        )
    location = cmd.add_mutually_exclusive_group(required=True)
    location.add_argument(
        "--workspace", help="Keep a full debugging workspace in a fresh directory"
    )
    location.add_argument(
        "--temporary", action="store_true", help="Create private scratch space for report --finish"
    )
    cmd.add_argument("--expect", help="Describe success up front and require a check named outcome")
    cmd.add_argument(
        "--target-repo", help="Local affected-code repository, if different from control"
    )
    cmd.add_argument("--target-ref", help="Affected-code revision; defaults to --ref")
    cmd.add_argument(
        "--require", action="append", help="Required check name; repeat for each planned stage"
    )
    cmd.add_argument(
        "--runner",
        default="host-agent",
        help="Runner/model label for provenance; never a credential",
    )
    cmd = sub.add_parser("patch", help="Generate and check a Git patch from target edits")
    cmd.add_argument("--workspace", required=True)
    cmd.add_argument("--output", required=True, help="Workspace-relative patch path under output/")
    cmd = sub.add_parser("check", help="Run a reviewed local command and retain redacted evidence")
    cmd.add_argument("--workspace", required=True)
    cmd.add_argument("--name", required=True)
    cmd.add_argument(
        "--cwd", default="control", help="Existing workspace-relative execution directory"
    )
    cmd.add_argument("--timeout", type=float, default=600, help="Command timeout in seconds")
    cmd.add_argument(
        "--expect-exit", type=int, default=0, help="Exact expected child exit; raw exit is retained"
    )
    cmd.add_argument(
        "--expect-output",
        action="append",
        default=[],
        help="Required literal in child output; repeat to assert more",
    )
    cmd.add_argument(
        "--absent",
        action="append",
        default=[],
        help="Workspace-relative path that must not exist after command",
    )
    cmd.add_argument(
        "--input-only",
        action="store_true",
        help="Input guard independent of target content; requires explicit --bind-path evidence",
    )
    cmd.add_argument(
        "--bind-path",
        action="append",
        default=[],
        help="Settled workspace-relative input/output to hash before/after and recheck in reports",
    )
    cmd.add_argument(
        "--env",
        action="append",
        default=[],
        help="Non-secret workflow input NAME=VALUE; repeat as needed",
    )
    cmd.add_argument("command", nargs=argparse.REMAINDER)
    cmd = sub.add_parser(
        "note", help="Record a blocked, skipped, or simulated stage without claiming success"
    )
    cmd.add_argument("--workspace", required=True)
    cmd.add_argument("--name", required=True)
    cmd.add_argument("--status", required=True, choices=("blocked", "skipped", "simulated"))
    cmd.add_argument("--reason", required=True)
    cmd = sub.add_parser("report", help="Summarize the result and optionally remove scratch files")
    cmd.add_argument("--workspace", required=True)
    cmd.add_argument(
        "--security-file",
        help="Workspace-relative controller security assessment JSON; omitted means not assessed",
    )
    cmd.add_argument("--observed", help="One sentence about what actually happened")
    cmd.add_argument("--next-step", help="Most useful improvement or next check")
    mode = cmd.add_mutually_exclusive_group()
    mode.add_argument(
        "--finish",
        action="store_true",
        help="Return the chat summary and remove the temporary workspace",
    )
    mode.add_argument(
        "--keep-report",
        action="store_true",
        help="Save only the Markdown report and remove scratch files",
    )
    args = parser.parse_args(argv)
    try:
        if args.action == "inspect":
            result = inspect(args.repo, args.ref, args.fullsend_dir)
        else:
            result = {
                "prepare": prepare,
                "patch": patch,
                "check": check,
                "note": note,
                "report": report,
            }[args.action](args)
        print(json.dumps(result, indent=2))
        return 0 if args.action == "note" or result.get("status", "passed") == "passed" else 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"error": redact(str(exc))}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
