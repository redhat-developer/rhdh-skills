#!/usr/bin/env python3
"""Patch an RHDH OLM Subscription and approve its pending InstallPlans.

The smoke chain keeps every Subscription on `installPlanApproval: Manual`, so an
upgrade happens only when a pending InstallPlan is approved, exactly as a
customer approves one. This script patches the Subscription (channel, and
optionally startingCSV, source and sourceNamespace), then:

- with `--target-csv`: approves a pending plan only when that plan installs
  `--target-csv`, then waits until the Subscription reports that CSV as
  `status.installedCSV` and the CSV itself is `Succeeded`. OLM can hold several
  unapproved plans at once: with a `startingCSV` it also resolves an upgrade plan
  for the channel head — sometimes alongside the initial plan, usually right
  after it is approved — and that plan must stay pending. So each poll approves
  the newest unapproved plan whose `spec.clusterServiceVersionNames` contains
  `--target-csv`, and never approves a plan that installs any other CSV. RHDH
  channel heads carry an `olm.skipRange` covering the whole stream, so OLM
  resolves an upgrade as one hop straight to the head. A non-target plan is
  refused only while no plan references the target at all — the target is
  neither approved nor installing — and only once it has stayed the newest
  unapproved plan for `STALE_PLAN_GRACE_SECONDS`, so a stale plan lingering
  while a repointed CatalogSource rolls out does not block anything. Polling
  also covers a plan not being generated yet.
- without `--target-csv`: approves whatever is pending right now and waits on
  `startingCSV`, else `installedCSV` (the original behaviour).

CatalogSource install is a different script (install-rhdh-catalog-source.sh).

Requires: oc. Python 3.9+ stdlib only.
"""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

DEFAULT_SUB_NS = "rhdh-operator"
DEFAULT_SUB_NAME = "rhdh"
DEFAULT_WAIT_SECONDS = 900
POLL_SECONDS = 10.0
STALE_PLAN_GRACE_SECONDS = 90
CSV_FAILED_GRACE_SECONDS = 120
APPROVE_PATCH = '{"spec":{"approved":true}}'


def log_err(msg: str) -> None:
    print(msg, file=sys.stderr)


class OcError(RuntimeError):
    """An oc invocation failed; the caller reports it instead of polling on."""


def subscription_patch(
    channel: str,
    starting_csv: str | None,
    source: str | None = None,
    source_namespace: str | None = None,
) -> dict[str, Any]:
    """Merge patch for the Subscription; optional fields appear only when given."""
    spec: dict[str, Any] = {"channel": channel}
    if starting_csv:
        spec["startingCSV"] = starting_csv
    if source:
        spec["source"] = source
    if source_namespace:
        spec["sourceNamespace"] = source_namespace
    return {"spec": spec}


def _items(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    return [item for item in payload.get("items") or [] if isinstance(item, dict)]


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _plan_name(item: dict[str, Any]) -> str:
    return str(_mapping(item.get("metadata")).get("name") or "")


def _plan_key(item: dict[str, Any]) -> tuple[int, str]:
    """Higher spec.generation is newer; ties break on creationTimestamp."""
    generation = _mapping(item.get("spec")).get("generation")
    try:
        number = int(generation)
    except (TypeError, ValueError):
        number = 0
    return number, str(_mapping(item.get("metadata")).get("creationTimestamp") or "")


def _is_unapproved(item: dict[str, Any]) -> bool:
    return _mapping(item.get("spec")).get("approved") is False


def unapproved_installplans(payload: Any) -> list[str]:
    names: list[str] = []
    for item in _items(payload):
        name = _plan_name(item)
        if name and _is_unapproved(item):
            names.append(name)
    return names


def newest_unapproved_installplan(payload: Any) -> str | None:
    """The plan OLM resolved last, or None when nothing is pending."""
    pending = [item for item in _items(payload) if _plan_name(item) and _is_unapproved(item)]
    if not pending:
        return None
    return _plan_name(max(pending, key=_plan_key))


def newest_unapproved_installplan_for_target(payload: Any, target_csv: str) -> str | None:
    """The newest pending plan that installs target_csv, or None when none does."""
    candidates: list[dict[str, Any]] = []
    for item in _items(payload):
        if not _plan_name(item) or not _is_unapproved(item):
            continue
        references = _mapping(item.get("spec")).get("clusterServiceVersionNames")
        if isinstance(references, list) and target_csv in references:
            candidates.append(item)
    if not candidates:
        return None
    return _plan_name(max(candidates, key=_plan_key))


def approved_plan_for_target(payload: Any, target_csv: str) -> str | None:
    """An approved plan for target_csv that has not failed: the target is installing."""
    for item in _items(payload):
        if _mapping(item.get("spec")).get("approved") is not True:
            continue
        references = _mapping(item.get("spec")).get("clusterServiceVersionNames")
        if not isinstance(references, list) or target_csv not in references:
            continue
        if _mapping(item.get("status")).get("phase") == "Failed":
            continue
        name = _plan_name(item)
        if name:
            return name
    return None


def failed_plans_for_target(payload: Any, target_csv: str) -> list[str]:
    """Plans that failed while resolving target_csv; OLM will never retry them."""
    names: list[str] = []
    for item in _items(payload):
        if _mapping(item.get("status")).get("phase") != "Failed":
            continue
        references = _mapping(item.get("spec")).get("clusterServiceVersionNames")
        if not isinstance(references, list) or target_csv not in references:
            continue
        name = _plan_name(item)
        if name:
            names.append(name)
    return names


def plan_csv_names(payload: Any, name: str) -> list[str]:
    """spec.clusterServiceVersionNames of the named plan: what it would install."""
    for item in _items(payload):
        if _plan_name(item) != name:
            continue
        references = _mapping(item.get("spec")).get("clusterServiceVersionNames")
        if not isinstance(references, list):
            return []
        return [str(reference) for reference in references]
    return []


def result_payload(
    *,
    dry_run: bool,
    namespace: str,
    name: str,
    channel: str,
    starting_csv: str | None,
    source: str | None = None,
    source_namespace: str | None = None,
    target_csv: str | None = None,
    ok: bool | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "dryRun": dry_run,
        "subscriptionNamespace": namespace,
        "subscriptionName": name,
        "channel": channel,
        "startingCSV": starting_csv or None,
        "targetCSV": target_csv or None,
    }
    if source:
        payload["source"] = source
    if source_namespace:
        payload["sourceNamespace"] = source_namespace
    if ok is not None:
        payload["ok"] = ok
    return payload


def format_oc(args: list[str]) -> str:
    return "oc " + " ".join(shlex.quote(a) for a in args)


def run_oc(
    oc: str,
    args: list[str],
    *,
    dry_run: bool,
    check: bool = True,
    capture: bool = False,
) -> subprocess.CompletedProcess[str]:
    if dry_run:
        print(format_oc(args))
        return subprocess.CompletedProcess(["oc", *args], 0, "", "")
    return subprocess.run(
        [oc, *args],
        check=check,
        text=True,
        capture_output=capture,
    )


def emit_result(
    payload: dict[str, Any],
    *,
    as_json: bool,
    starting_csv: str | None,
) -> None:
    if as_json:
        json.dump(payload, sys.stdout)
        sys.stdout.write("\n")
        return
    if payload["dryRun"]:
        print("dry-run: true")
    else:
        print("ok: true")
    print(f"subscription: {payload['subscriptionNamespace']}/{payload['subscriptionName']}")
    print(f"channel: {payload['channel']}")
    if starting_csv:
        print(f"startingCSV: {starting_csv}")
    if payload.get("source"):
        print(f"source: {payload['source']}")
    if payload.get("targetCSV"):
        print(f"targetCSV: {payload['targetCSV']}")


def _captured(oc: str, args: list[str]) -> str:
    got = run_oc(oc, args, dry_run=False, check=False, capture=True)
    if got.returncode != 0:
        raise OcError((got.stderr or got.stdout or f"{format_oc(args)} failed").strip())
    return got.stdout or ""


def _get_json(oc: str, args: list[str]) -> Any:
    try:
        return json.loads(_captured(oc, args) or "{}")
    except json.JSONDecodeError:
        return {}


def _get_text(oc: str, args: list[str]) -> str:
    return _captured(oc, args).strip()


def list_installplans(oc: str, namespace: str) -> Any:
    return _get_json(oc, ["-n", namespace, "get", "installplan", "-o", "json"])


def csv_status(oc: str, namespace: str, csv_name: str) -> dict[str, str]:
    """status.phase/reason/message of a CSV; empty strings when it is absent."""
    try:
        payload = _get_json(oc, ["-n", namespace, "get", f"csv/{csv_name}", "-o", "json"])
    except OcError as exc:
        if "notfound" in str(exc).lower():
            return {"phase": "", "reason": "", "message": ""}
        raise
    status = _mapping(_mapping(payload).get("status"))
    return {
        "phase": str(status.get("phase") or ""),
        "reason": str(status.get("reason") or ""),
        "message": str(status.get("message") or ""),
    }


def csv_phase(oc: str, namespace: str, csv_name: str) -> str:
    return csv_status(oc, namespace, csv_name)["phase"]


def installplan_phase(oc: str, namespace: str, name: str) -> str:
    return _get_text(
        oc, ["-n", namespace, "get", f"installplan/{name}", "-o", "jsonpath={.status.phase}"]
    )


def installed_csv(oc: str, namespace: str, sub_name: str) -> str:
    return _get_text(
        oc,
        [
            "-n",
            namespace,
            "get",
            f"subscription/{sub_name}",
            "-o",
            "jsonpath={.status.installedCSV}",
        ],
    )


def approve_installplan(oc: str, namespace: str, name: str) -> bool:
    done = run_oc(
        oc,
        [
            "-n",
            namespace,
            "patch",
            "installplan",
            name,
            "--type",
            "merge",
            "-p",
            APPROVE_PATCH,
        ],
        dry_run=False,
        check=False,
        capture=True,
    )
    if done.returncode != 0:
        log_err((done.stderr or done.stdout or f"failed to approve InstallPlan {name}").strip())
        return False
    return True


def target_reached(
    oc: str,
    namespace: str,
    sub_name: str,
    target_csv: str,
    *,
    phase: str | None = None,
) -> bool:
    if installed_csv(oc, namespace, sub_name) != target_csv:
        return False
    if phase is None:
        phase = csv_phase(oc, namespace, target_csv)
    return phase == "Succeeded"


def wait_for_target(
    oc: str,
    namespace: str,
    sub_name: str,
    target_csv: str,
    *,
    wait_seconds: int,
    poll_seconds: float = POLL_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Approve a plan only when it installs target_csv; wait for that CSV to succeed.

    OLM may hold several unapproved plans at once — the `startingCSV` initial
    plan and a channel-head upgrade plan, which can appear alongside it or right
    after it is approved — so each poll approves the newest plan that contains
    target_csv and leaves every other plan alone, including a newer head plan
    that stays pending during the install. A non-target plan is refused only
    when no plan references target_csv at all, and only once it has been the
    newest unapproved plan continuously for STALE_PLAN_GRACE_SECONDS: a stale
    plan can still be newest while a repointed CatalogSource rolls out. The
    grace timer resets when a target plan appears, the target starts
    installing, nothing is pending, or the newest pending plan changes. A
    target CSV that stays Failed for CSV_FAILED_GRACE_SECONDS fails the run
    early with its status reason and message.
    """
    deadline = clock() + wait_seconds
    stale_plan: str | None = None
    stale_since = 0.0
    csv_failed_since: float | None = None
    while True:
        try:
            now = clock()
            status = csv_status(oc, namespace, target_csv)
            if target_reached(oc, namespace, sub_name, target_csv, phase=status["phase"]):
                return 0
            if status["phase"] == "Failed":
                if csv_failed_since is None:
                    csv_failed_since = now
                elif now - csv_failed_since >= CSV_FAILED_GRACE_SECONDS:
                    detail = "; ".join(
                        part
                        for part in (
                            f"reason={status['reason']}" if status["reason"] else "",
                            f"message={status['message']}" if status["message"] else "",
                        )
                        if part
                    )
                    log_err(
                        f"CSV {target_csv} is Failed"
                        + (f" ({detail})" if detail else "")
                        + f"; still Failed after {CSV_FAILED_GRACE_SECONDS:g}s"
                    )
                    return 1
            else:
                csv_failed_since = None
            plans = list_installplans(oc, namespace)
            failed = failed_plans_for_target(plans, target_csv)
            if failed:
                log_err(
                    f"InstallPlan {failed[0]} is Failed (target {target_csv}); "
                    f"delete it (oc -n {namespace} delete installplan {failed[0]}) "
                    "and re-run to force a fresh resolution"
                )
                return 1
            target_plan = newest_unapproved_installplan_for_target(plans, target_csv)
            if target_plan:
                stale_plan = None
                stale_since = 0.0
                print(f"approving InstallPlan {target_plan}")
                if not approve_installplan(oc, namespace, target_plan):
                    return 1
            elif approved_plan_for_target(plans, target_csv):
                # The target is already installing. A newer head plan may stay
                # pending beside the approved plan for the whole install; that
                # is not the channel head running past the target.
                stale_plan = None
                stale_since = 0.0
            else:
                # Nothing references the target, so the newest unapproved plan is
                # a non-target one: the only plan that may be refused.
                pending = newest_unapproved_installplan(plans)
                resolves = plan_csv_names(plans, pending) if pending else []
                if not pending:
                    stale_plan = None
                    stale_since = 0.0
                elif pending != stale_plan:
                    stale_plan = pending
                    stale_since = now
                    log_err(
                        f"InstallPlan {pending} resolves {', '.join(resolves) or 'nothing'}, "
                        f"not {target_csv}; rechecking for "
                        f"{STALE_PLAN_GRACE_SECONDS:g}s before refusing"
                    )
                elif now - stale_since >= STALE_PLAN_GRACE_SECONDS:
                    log_err(
                        f"InstallPlan {pending} resolves {', '.join(resolves) or 'nothing'}, "
                        f"not {target_csv}; refusing to approve (the channel head is "
                        "past the target, or the target needs an intermediate hop: "
                        "approve that hop first)"
                    )
                    return 1
            if now >= deadline:
                current = installed_csv(oc, namespace, sub_name) or "none"
                log_err(
                    f"{namespace}/{sub_name} did not reach {target_csv} "
                    f"within {wait_seconds}s (installedCSV={current})"
                )
                return 1
        except OcError as exc:
            log_err(str(exc))
            return 1
        sleep(poll_seconds)


def approve_pending(oc: str, namespace: str) -> int:
    """Approve every plan pending right now (no --target-csv)."""
    for name in unapproved_installplans(list_installplans(oc, namespace)):
        if not approve_installplan(oc, namespace, name):
            return 1
        if installplan_phase(oc, namespace, name) == "Failed":
            log_err(f"InstallPlan {name} is Failed")
            return 1
    return 0


def wait_for_csv(oc: str, namespace: str, csv_name: str, wait_seconds: int) -> int:
    waited = run_oc(
        oc,
        [
            "-n",
            namespace,
            "wait",
            f"csv/{csv_name}",
            "--for=jsonpath={.status.phase}=Succeeded",
            f"--timeout={wait_seconds}s",
        ],
        dry_run=False,
        check=False,
    )
    if waited.returncode != 0:
        log_err(f"CSV {csv_name} did not reach Succeeded")
        return 1
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Patch the RHDH operator Subscription and approve a pending InstallPlan.",
    )
    parser.add_argument("--channel", required=True, help="Subscription spec.channel")
    parser.add_argument(
        "--starting-csv", default="", help="Subscription spec.startingCSV (optional)"
    )
    parser.add_argument(
        "--source",
        default="",
        help="Subscription spec.source, e.g. redhat-operators (optional)",
    )
    parser.add_argument(
        "--source-namespace",
        default="",
        help="Subscription spec.sourceNamespace (optional)",
    )
    parser.add_argument(
        "--target-csv",
        default="",
        help="Wait until this CSV is installedCSV and Succeeded (optional)",
    )
    parser.add_argument(
        "--subscription-namespace",
        default=DEFAULT_SUB_NS,
        help=f"Namespace of the Subscription (default: {DEFAULT_SUB_NS})",
    )
    parser.add_argument(
        "--subscription-name",
        default=DEFAULT_SUB_NAME,
        help=f"Subscription name (default: {DEFAULT_SUB_NAME})",
    )
    parser.add_argument(
        "--wait-seconds",
        type=int,
        default=DEFAULT_WAIT_SECONDS,
        help=f"Seconds to wait for the CSV (default: {DEFAULT_WAIT_SECONDS})",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print oc commands; do not run them")
    parser.add_argument("--json", action="store_true", dest="as_json", help="JSON object on stdout")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    starting_csv = args.starting_csv or None
    source = args.source or None
    source_namespace = args.source_namespace or None
    target_csv = args.target_csv or None
    oc = shutil.which("oc")
    if not args.dry_run and not oc:
        log_err(f"{Path(__file__).name}: oc is not on PATH")
        return 2
    oc_bin = oc or "oc"

    patch = json.dumps(
        subscription_patch(args.channel, starting_csv, source, source_namespace),
        separators=(",", ":"),
    )
    try:
        return _run(
            args,
            oc_bin,
            starting_csv,
            source,
            source_namespace,
            target_csv,
            patch,
        )
    except subprocess.CalledProcessError as exc:
        err = (exc.stderr or exc.stdout or str(exc)).strip()
        if err:
            log_err(err)
        return 1
    except OcError as exc:
        log_err(str(exc))
        return 1


def _run(
    args: argparse.Namespace,
    oc_bin: str,
    starting_csv: str | None,
    source: str | None,
    source_namespace: str | None,
    target_csv: str | None,
    patch: str,
) -> int:
    run_oc(
        oc_bin,
        [
            "-n",
            args.subscription_namespace,
            "patch",
            "subscription",
            args.subscription_name,
            "--type",
            "merge",
            "-p",
            patch,
        ],
        dry_run=args.dry_run,
    )

    if args.dry_run:
        emit_result(
            result_payload(
                dry_run=True,
                namespace=args.subscription_namespace,
                name=args.subscription_name,
                channel=args.channel,
                starting_csv=starting_csv,
                source=source,
                source_namespace=source_namespace,
                target_csv=target_csv,
            ),
            as_json=args.as_json,
            starting_csv=starting_csv,
        )
        return 0

    if target_csv:
        code = wait_for_target(
            oc_bin,
            args.subscription_namespace,
            args.subscription_name,
            target_csv,
            wait_seconds=args.wait_seconds,
        )
    else:
        code = approve_pending(oc_bin, args.subscription_namespace)
        if code == 0:
            csv_name = starting_csv or installed_csv(
                oc_bin, args.subscription_namespace, args.subscription_name
            )
            if not csv_name:
                log_err(
                    "no startingCSV / installedCSV to wait on in "
                    f"{args.subscription_namespace}/{args.subscription_name}"
                )
                return 1
            code = wait_for_csv(oc_bin, args.subscription_namespace, csv_name, args.wait_seconds)
    if code != 0:
        return code

    emit_result(
        result_payload(
            dry_run=False,
            namespace=args.subscription_namespace,
            name=args.subscription_name,
            channel=args.channel,
            starting_csv=starting_csv,
            source=source,
            source_namespace=source_namespace,
            target_csv=target_csv,
            ok=True,
        ),
        as_json=args.as_json,
        starting_csv=starting_csv,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
