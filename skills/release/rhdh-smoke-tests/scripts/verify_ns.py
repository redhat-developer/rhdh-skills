#!/usr/bin/env python3
"""Verify an RHDH smoke-test namespace: pods, Guest token, packages API.

Requires: oc. Python 3.9+ stdlib only. A current oc session.
The Guest JWT is held in memory for the packages request and is never printed.
Guest and packages are retried until ok or ``--wait-seconds`` (default 600), so a
still-starting pod reports "not ready after Ns" instead of a hard auth failure.
A successful run also reports the Guest ``userEntityRef`` as sign-in evidence.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

BAD_POD_RE = re.compile(r"ImagePullBackOff|ErrImagePull|CrashLoopBackOff|OOMKilled")
DEPLOY_RE = re.compile(r"developer-hub|backstage")
# Real auth failures only. A bare "401"/"403" matches inside sha256/sha512 digests,
# which made a healthy install look like an auth failure.
PLUGIN_AUTH_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:http|status|status[_-]?code|code|error|err)\b[^\n]{0,32}\b(?:401|403)\b"
    r"|\b(?:401|403)\b[^\n]{0,32}\b(?:unauthorized|forbidden|denied)\b"
    r"|\bE40[13]\b"
    r"|\b(?:unauthorized|forbidden)\b"
    r")"
)
HTTP_TIMEOUT = 30
POLL_SECONDS = 15
# Failures that can still clear while the pod starts.
RETRYABLE = frozenset({"no-guest-token", "packages-low", "pod-pending"})
# A crashloop or an auth rejection only gets worse; do not burn the whole wait.
TERMINAL = frozenset({"bad-pod", "plugin-auth"})


def log_err(msg: str) -> None:
    print(msg, file=sys.stderr)


def guest_token(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    ident = data.get("backstageIdentity") or {}
    if not isinstance(ident, dict):
        ident = {}
    token = ident.get("token") or data.get("token") or ""
    return str(token) if token else ""


def guest_user(data: Any) -> str:
    """``userEntityRef`` from a guest refresh response, for sign-in evidence."""
    if not isinstance(data, dict):
        return ""
    ident = data.get("backstageIdentity") or {}
    if not isinstance(ident, dict):
        ident = {}
    identity = ident.get("identity") or {}
    if not isinstance(identity, dict):
        identity = {}
    ref = identity.get("userEntityRef") or ""
    return str(ref) if ref else ""


def packages_len(data: Any) -> int:
    """Count catalog packages from /api/extensions/packages.

    Current API is ``{items, totalItems}``. Prefer ``totalItems``, then
    ``len(items)``, then a bare JSON array.
    """
    if isinstance(data, list):
        return len(data)
    if not isinstance(data, dict):
        return 0
    total = data.get("totalItems")
    if isinstance(total, int) and not isinstance(total, bool):
        return total
    if isinstance(total, str) and total.isdigit():
        return int(total)
    items = data.get("items")
    if isinstance(items, list):
        return len(items)
    return 0


def pod_pending(data: Any) -> list[str]:
    """Pod names that are Pending or report an Unschedulable condition."""
    names: list[str] = []
    items = data.get("items") if isinstance(data, dict) else None
    for pod in items or []:
        if not isinstance(pod, dict):
            continue
        status = pod.get("status") or {}
        conditions = status.get("conditions") or []
        reasons = " ".join(str(c.get("reason") or "") for c in conditions if isinstance(c, dict))
        if status.get("phase") == "Pending" or "Unschedulable" in reasons:
            name = (pod.get("metadata") or {}).get("name") or "?"
            names.append(str(name))
    return names


def _reason(container: dict[str, Any], *path: str) -> str:
    value: Any = container
    for key in path:
        if not isinstance(value, dict):
            return ""
        value = value.get(key)
    return str(value or "")


def _container_faults(container: Any, *, regular: bool) -> list[str]:
    if not isinstance(container, dict):
        return []
    reasons = [
        _reason(container, "state", "waiting", "reason"),
        _reason(container, "state", "terminated", "reason"),
    ]
    # An init container that was OOMKilled once and then completed on retry has
    # recovered; a recurring OOM shows up as CrashLoopBackOff in state.waiting.
    if regular and container.get("ready") is not True:
        reasons.append(_reason(container, "lastState", "terminated", "reason"))
    return [reason for reason in reasons if reason and BAD_POD_RE.search(reason)]


def pod_fault(data: Any) -> list[str]:
    """Terminal container faults from an ``oc get pods -o json`` payload.

    Current ``state.waiting.reason`` and ``state.terminated.reason`` count for
    regular and init containers. ``lastState.terminated.reason`` counts only
    for a regular container that is not ready.
    """
    reasons: list[str] = []
    items = data.get("items") if isinstance(data, dict) else None
    for pod in items or []:
        if not isinstance(pod, dict):
            continue
        status = pod.get("status")
        if not isinstance(status, dict):
            continue
        for containers, regular in (
            (status.get("containerStatuses") or [], True),
            (status.get("initContainerStatuses") or [], False),
        ):
            for container in containers:
                for reason in _container_faults(container, regular=regular):
                    if reason not in reasons:
                        reasons.append(reason)
    return reasons


def report_pod_faults(ns: str, reasons: list[str]) -> None:
    log_err(f"bad pod reason in {ns}:")
    for reason in reasons:
        log_err(reason)


def should_retry(failures: list[str], elapsed: float, wait_seconds: int) -> bool:
    """Retry only while something can still clear and time remains."""
    if TERMINAL.intersection(failures):
        return False
    return elapsed < wait_seconds and bool(RETRYABLE.intersection(failures))


def first_matching_line(text: str, pattern: re.Pattern[str]) -> str:
    for line in text.splitlines():
        if pattern.search(line):
            return line.strip()
    return ""


def parse_json(raw: str) -> Any:
    try:
        return json.loads(raw) if raw else None
    except json.JSONDecodeError:
        return None


def get_pods(oc: str, ns: str) -> Any:
    """One pods listing per poll, shared by the fault and pending checks."""
    return parse_json(run_oc(oc, ["-n", ns, "get", "pods", "-o", "json"]).stdout or "")


def is_https_url(url: str) -> bool:
    """Whether *url* is an https URL with a host: the only kind this tool opens."""
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == "https" and bool(parts.hostname)


def http_body(url: str, *, method: str = "GET", token: str | None = None) -> str:
    # This is the only urlopen call site. A Route is always https, so anything
    # else is refused up front: a mis-set --url cannot become a file:// or
    # plaintext request.
    if not is_https_url(url):
        return ""
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, method=method, headers=headers)
    if method == "POST":
        req.data = b""
    try:
        # Scheme is https-only per the guard above; B310 is about urlopen also
        # accepting file: and custom schemes.
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:  # nosec B310
            return resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return ""


def run_oc(oc: str, args: list[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run([oc, *args], check=check, text=True, capture_output=True)


def guest_probe(url: str, min_packages: int) -> tuple[int, list[str], str]:
    """One Guest sign-in and packages attempt: (packages, failures, userEntityRef)."""
    refresh = parse_json(http_body(f"{url}/api/auth/guest/refresh", method="POST"))
    token = guest_token(refresh)
    if not token:
        return 0, ["no-guest-token"], ""
    user = guest_user(refresh)
    pack_json = parse_json(http_body(f"{url}/api/extensions/packages", token=token))
    packages = packages_len(pack_json)
    if packages < min_packages:
        return packages, ["packages-low"], user
    return packages, [], user


def fetch_logs(oc: str, ns: str, deploy: str) -> tuple[str, bool]:
    """Return (log text, auth failure) from install-dynamic-plugins."""
    plugin_log = run_oc(
        oc,
        ["-n", ns, "logs", f"deploy/{deploy}", "-c", "install-dynamic-plugins", "--tail=200"],
    )
    text = plugin_log.stdout or ""
    if text:
        return text, bool(PLUGIN_AUTH_RE.search(text))
    all_logs = run_oc(oc, ["-n", ns, "logs", f"deploy/{deploy}", "--all-containers", "--tail=50"])
    return all_logs.stdout or "", False


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Verify pods, Guest sign-in, and the extensions packages API in an RHDH "
            "smoke-test namespace."
        ),
    )
    parser.add_argument("-n", "--namespace", required=True, help="Namespace to check")
    parser.add_argument(
        "--url", default="", help="RHDH base URL, https (default: first matching Route)"
    )
    parser.add_argument(
        "--min-packages",
        type=int,
        default=1,
        help="packages totalItems (or items length) must be >= N (default: 1)",
    )
    parser.add_argument(
        "--wait-seconds",
        type=int,
        default=600,
        help="retry Guest/packages/pending pods for up to N seconds (default: 600)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="print container log tails even when the check passes",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="JSON object on stdout (warnings still on stderr)",
    )
    return parser.parse_args(argv)


def emit_result(
    *,
    as_json: bool,
    namespace: str,
    url: str,
    deploy: str,
    packages: int,
    guest_user_ref: str,
    failures: list[str],
) -> None:
    if as_json:
        json.dump(
            {
                "namespace": namespace,
                "url": url,
                "packages": packages,
                "guest": {
                    "ok": bool(guest_user_ref),
                    "userEntityRef": guest_user_ref or None,
                },
                "ok": not failures,
                "failures": failures,
            },
            sys.stdout,
        )
        sys.stdout.write("\n")
        return
    print(f"namespace: {namespace}")
    print(f"url: {url}")
    print(f"deploy: {deploy}")
    print(f"Total items: {packages}")
    if guest_user_ref:
        print(f"Guest: ok ({guest_user_ref})")
    if failures:
        print(f"failures: {' '.join(failures)}")
    else:
        print("ok: true")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    oc = shutil.which("oc")
    if not oc:
        log_err(f"{Path(__file__).name}: oc is not on PATH")
        return 2

    failures: list[str] = []
    packages = 0
    deploy = ""
    rhdh_url = args.url
    ns = args.namespace
    guest_user_ref = ""

    if run_oc(oc, ["get", "ns", ns]).returncode != 0:
        log_err(f"namespace not found: {ns}")
        failures.append("namespace-missing")

    pod_json = get_pods(oc, ns)
    faults = pod_fault(pod_json)
    if faults:
        report_pod_faults(ns, faults)
        failures.append("bad-pod")

    deploys = run_oc(
        oc,
        ["-n", ns, "get", "deploy", "-o", 'jsonpath={range .items[*]}{.metadata.name}{"\\n"}{end}'],
    )
    deploy = first_matching_line(deploys.stdout or "", DEPLOY_RE)
    if not deploy:
        log_err(f"no developer-hub/backstage Deployment in {ns}")
        failures.append("no-deploy")

    if not rhdh_url:
        routes = run_oc(
            oc,
            ["-n", ns, "get", "route", "-o", 'jsonpath={range .items[*]}{.spec.host}{"\\n"}{end}'],
        )
        host = first_matching_line(routes.stdout or "", DEPLOY_RE)
        if host:
            rhdh_url = f"https://{host}"

    if rhdh_url and not is_https_url(rhdh_url):
        log_err(f"--url must be an https URL, not {rhdh_url!r}")
        rhdh_url = ""

    if not rhdh_url:
        log_err("no Route host and no https --url")
        failures.append("no-url")

    start = time.monotonic()
    readiness: list[str] = []
    plugin_text = ""
    backend_text = ""
    while not TERMINAL.intersection(failures):
        readiness = []
        pod_json = get_pods(oc, ns)
        faults = pod_fault(pod_json)
        if faults:
            report_pod_faults(ns, faults)
            readiness.append("bad-pod")
        pending = pod_pending(pod_json)
        if pending:
            log_err(f"Pending/Unschedulable pods in {ns}: {' '.join(pending)}")
            readiness.append("pod-pending")
        if rhdh_url:
            packages, guest_failures, guest_user_ref = guest_probe(rhdh_url, args.min_packages)
            readiness.extend(guest_failures)
        if deploy:
            plugin_text, auth_failed = fetch_logs(oc, ns, deploy)
            backend_text = (
                run_oc(
                    oc,
                    ["-n", ns, "logs", f"deploy/{deploy}", "-c", "backstage-backend", "--tail=50"],
                ).stdout
                or ""
            )
            if auth_failed:
                log_err("401/403 in install-dynamic-plugins logs")
                readiness.append("plugin-auth")
        elapsed = time.monotonic() - start
        if not should_retry(readiness, elapsed, args.wait_seconds):
            break
        log_err(f"not ready ({' '.join(readiness)}); retrying in {POLL_SECONDS}s")
        time.sleep(POLL_SECONDS)

    if readiness:
        log_err(f"not ready after {int(time.monotonic() - start)}s: {' '.join(readiness)}")
        failures.extend(readiness)

    if args.verbose or failures:
        for text in (plugin_text, backend_text):
            if text:
                print(text, file=sys.stderr, end="" if text.endswith("\n") else "\n")

    emit_result(
        as_json=args.as_json,
        namespace=ns,
        url=rhdh_url,
        deploy=deploy,
        packages=packages,
        guest_user_ref=guest_user_ref,
        failures=failures,
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
