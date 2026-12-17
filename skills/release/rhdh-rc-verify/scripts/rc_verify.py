#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""Verify an RHDH release candidate against nightly Prow jobs and GitHub sanity runs.

A release candidate is announced by a bot in Slack with the digest of every image
it ships. This script answers the only question that matters before a release
goes to GA: did the automated coverage actually test *that* build, and which
required jobs did not.

Subcommands (all read-only; the script never triggers, comments, or posts):

  parse       Slack announcement text (stdin or --file) -> JSON
  preflight   resolve every announced Quay tag and digest, read the RC chart
  scan        classify recent nightly runs per job on the release branch
  plan        required-job gaps for the stream, with /rhdh-prow-trigger inputs
  sanity      release plugin sanity and catalog index sanity runs on GitHub

Typical session:

  rc_verify.py parse --file announcement.txt > /tmp/rc.json
  rc_verify.py preflight --announcement /tmp/rc.json
  rc_verify.py scan --announcement /tmp/rc.json --since 2026-12-16T00:00:00Z
  rc_verify.py plan --announcement /tmp/rc.json --scan /tmp/scan.json

Network: anonymous Quay registry v2, public Prow results bucket, and the `gh`
CLI for GitHub. Nothing needs a credential. Every request has a timeout and a
failure is reported as `unknown` for that item rather than aborting the report.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import http.client
import io
import json
import re
import shlex
import subprocess
import sys
import tarfile
import threading
import urllib.error
import urllib.parse
import urllib.request

# --- Constants ---

USER_AGENT = "rhdh-skills-rc-verify"

PROW = "https://prow.ci.openshift.org"
GCS = "https://storage.googleapis.com"
RESULTS_BUCKET = "test-platform-results-public"
QUAY = "https://quay.io"

RHDH_REPO = "redhat-developer/rhdh"
OVERLAY_REPO = "redhat-developer/rhdh-plugin-export-overlays"
REPOS = {"rhdh": RHDH_REPO, "overlays": OVERLAY_REPO}

SANITY_REPO = "redhat-developer/rhdh-plugin-export-overlays"
SANITY_ISSUE = "4557"
SANITY_WORKFLOW = "catalog-index-sanity.yaml"
# The release-sanity harness and the per-branch catalog-index sanity runs exist
# from the 2.1 harness onward. 1.10 has neither, and says so instead of guessing.
HARNESS_MIN_STREAM = (2, 1)

DEFAULT_SINCE_DAYS = 4
DEFAULT_MAX_RUNS = 4
DEFAULT_TIMEOUT = 30
SCAN_WORKERS = 8
# A build log can be tens of megabytes. Keep the head and the tail: the setup
# lines that name the images sit at the start, the chart pulls and failures at
# the end, and nothing in between changes a verdict.
MAX_RESPONSE_BYTES = 64 * 1024 * 1024

INDEX_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
IMAGE_REF_RE = re.compile(
    r"(?P<ref>(?:(?:[a-z0-9-]+\.)+[a-z0-9-]+|localhost)(?::\d+)?/[A-Za-z0-9._/-]+)"
    r"(?:@(?P<digest>sha256:[0-9a-f]{64}))?"
)
# A value that is safe to put in a command we print. Anything else is reported
# instead of being interpolated: the announcement is pasted text, not input we
# control.
CHART_VERSION_RE = re.compile(r"\d+\.\d+-\d+(?:-CI)?")
TAG_RE = re.compile(r"\d+\.\d+(?:-\d+)?")

# Component names are the vocabulary of the whole report: every log line, every
# announced image, and every required-job entry speaks them.
COMPONENT_BY_REPOSITORY = {
    "rhdh/rhdh-hub-rhel9": "hub",
    "rhdh/rhdh-hub-rhel10": "hub",
    "rhdh/rhdh-rhel9-operator": "operator",
    "rhdh/rhdh-rhel10-operator": "operator",
    "rhdh/rhdh-operator-bundle": "operator-bundle",
    "rhdh/plugin-catalog-index": "catalog-index",
    "rhdh/chart": "chart",
    "rhdh/rhdh-must-gather-rhel9": "must-gather",
    "rhdh/rhdh-must-gather-rhel10": "must-gather",
    "rhdh/rhdh-rag-content-rhel9": "rag-content",
    "rhdh/rhdh-rag-content-rhel10": "rag-content",
}

STATUS = {
    "rc": ("✅", "rc"),
    "partial": ("◐", "partial"),
    "newer": ("⏩", "newer"),
    "older": ("❌", "older"),
    "unverified": ("❔", "unverified"),
    "running": ("⏳", "running"),
    "not-run": ("⛔", "not-run"),
}
# Best run wins: a job that tested the RC once is covered even if a later
# nightly moved on.
VERDICT_RANK = {
    "rc": 5,
    "partial": 4,
    "newer": 3,
    "unverified": 2,
    "older": 1,
    "running": 0,
}


class RcVerifyError(RuntimeError):
    """A failure the CLI reports as a message instead of a traceback."""


# --- Announcement parsing (pure) ---

SLACK_LINK = re.compile(r"<(?P<url>[^|>\s]+)\|(?P<label>[^>]+)>|<(?P<bare>[^>\s]+)>")
VERSION = re.compile(r"(?<![\d.])(\d+)\.(\d+)\.(\d+)(?![\d.])")
RC_NUMBER = re.compile(r"\bRC\s*(\d+)(?!\.\d)", re.IGNORECASE)
ANNOUNCEMENT_IMAGE = re.compile(
    r"(?:^|[\s`(\[])"
    r"(?P<ref>(?:(?:[a-z0-9-]+\.)+[a-z0-9-]+|localhost)(?::\d+)?/[A-Za-z0-9._/-]+)"
    r"(?:@(?P<digest>sha256:[0-9a-f]{64}))?"
    r"[ \t]*\((?P<tag>[^)\n]{1,80})\)",
    re.MULTILINE,
)
CHART_INSTALL = re.compile(r"install\.sh\s+(?P<build>\d+\.\d+-\d+)(?P<ci>-CI)?")
CHART_NAMESPACE = re.compile(r"--namespace\s+(?P<namespace>[A-Za-z0-9._-]+)")


def _strip_slack_links(text: str) -> str:
    """Reduce Slack `<url|label>` and `<url>` markup to the label or the URL."""
    return SLACK_LINK.sub(lambda match: match.group("label") or match.group("bare") or "", text)


def _split_ref(ref: str) -> tuple[str, str]:
    """Split an image reference into registry and repository."""
    head, _, rest = ref.partition("/")
    if rest and ("." in head or ":" in head or head == "localhost"):
        return head, rest
    return "docker.io", ref


def component_for(repository: str) -> str:
    """Map an image repository to the component name the report uses."""
    if repository in COMPONENT_BY_REPOSITORY:
        return COMPONENT_BY_REPOSITORY[repository]
    if "rhdh-hub-rhel" in repository:
        return "hub"
    # Bundle before operator: `rhdh-operator-bundle` also ends in `-bundle`, and
    # a future stream may rename either one.
    if repository.endswith("-operator-bundle"):
        return "operator-bundle"
    if repository.endswith("-operator"):
        return "operator"
    if repository.endswith("plugin-catalog-index"):
        return "catalog-index"
    if repository.endswith("/chart"):
        return "chart"
    return "other"


def _header_line(text: str) -> str:
    """Return the announcement headline, which is the line that names the version."""
    candidates = text.splitlines()
    for line in candidates:
        lowered = line.lower()
        if ("available" in lowered or "ready for testing" in lowered) and VERSION.search(line):
            return line
    for line in candidates:
        if "rc" in line.lower() and VERSION.search(line):
            return line
    return ""


def announcement_image(ref: str, digest: str, tag: str) -> dict:
    """Describe one announced image with its component and parsed location."""
    registry, repository = _split_ref(ref)
    return {
        "component": component_for(repository),
        "ref": ref,
        "registry": registry,
        "repository": repository,
        "digest": digest or None,
        "tag": tag.strip(),
    }


def parse_announcement(text: str) -> dict:
    """Parse an RC announcement message into the structure the other commands use.

    The message shape drifts between streams and between writers: `RC 1.10.9`,
    `2.1.1 RC1`, `RC3 2.1.0`, bold with `*` or italic with `_`, and Slack links
    or code spans around the image list. Only two things are load-bearing — the
    version and the build numbers — so everything else is recovered leniently
    and left null when absent.
    """
    cleaned = _strip_slack_links(text)
    header = _header_line(cleaned)

    version_match = VERSION.search(header)
    if version_match is None:
        raise RcVerifyError(
            "No RHDH version found. Paste the whole RC announcement, including the "
            "line that says the candidate is available for testing."
        )
    major, minor, patch = (int(part) for part in version_match.groups())
    stream = f"{major}.{minor}"
    rc_match = RC_NUMBER.search(header)

    images: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for match in ANNOUNCEMENT_IMAGE.finditer(cleaned):
        image = announcement_image(match.group("ref"), match.group("digest"), match.group("tag"))
        key = (image["ref"], image["tag"])
        if key in seen:
            continue
        seen.add(key)
        images.append(image)

    components = {
        image["component"]: dict(image)
        for image in images
        if image["component"] != "other" and image["component"] != "chart"
    }

    chart: dict | None = None
    chart_image = next((image for image in images if image["component"] == "chart"), None)
    install = CHART_INSTALL.search(cleaned)
    if chart_image is not None or install is not None:
        build = ""
        digest = None
        if chart_image is not None:
            build = chart_image["tag"].strip()
            digest = chart_image["digest"]
        elif install is not None:
            build = install.group("build")
        build = build[:-3] if build.endswith("-CI") else build
        namespace = CHART_NAMESPACE.search(cleaned)
        chart = {
            "build": build,
            "version": f"{build}-CI" if build else None,
            "tag": build or None,
            "digest": digest,
            "namespace": namespace.group("namespace") if namespace else None,
        }

    return {
        "version": f"{major}.{minor}.{patch}",
        "stream": stream,
        "kind": "y-stream" if patch == 0 else "z-stream",
        "rc": int(rc_match.group(1)) if rc_match else None,
        "branch": f"release-{stream}",
        "header": header.strip(),
        "chart": chart,
        "components": components,
        "images": images,
        "rhec_images": [image for image in images if image["registry"] != "quay.io"],
    }


# --- Evidence parsing (pure) ---

LOG_PATTERNS = (
    (
        "hub",
        re.compile(r"Using image: (?P<ref>\S+), with digest: (?P<digest>sha256:[0-9a-f]{64})"),
    ),
    (
        "hub",
        re.compile(r"\[runtime\] Pinned application (?P<ref>\S+?)@(?P<digest>sha256:[0-9a-f]{64})"),
    ),
    (
        "catalog-index",
        re.compile(
            r"\[runtime\] Pinned application \S+ and catalog "
            r"(?P<ref>\S+?)@(?P<digest>sha256:[0-9a-f]{64})"
        ),
    ),
    ("catalog-index", re.compile(r"Using CATALOG_INDEX_IMAGE: (?P<ref>\S+)")),
    ("catalog-index", re.compile(r"catalogIndex\.image\.digest=(?P<digest>sha256:[0-9a-f]{64})")),
    ("chart", re.compile(r"oci://quay\.io/rhdh/chart\s+--version\s+(?P<version>\S+)")),
    (
        "chart",
        re.compile(r"\[RHDHDeployment\] Helm chart version resolved to: (?P<version>\S+)"),
    ),
    (
        "chart",
        re.compile(r"(?m)^\s*(?:\(stderr\)\s*)?Pulled: quay\.io/rhdh/chart:(?P<version>\S+)"),
    ),
    (
        "operator",
        re.compile(r"RHDH operator install: (?P<kind>csv|operator|bundle|iib)=(?P<value>\S+)"),
    ),
)
OPERATOR_CSV = re.compile(
    r"clusterserviceversion\.operators\.coreos\.com/rhdh-operator\.v(\d+\.\d+\.\d+)"
)
# A step log line may carry the time it was written, e.g.
# `[2026-12-17T02:37:03Z] ℹ Using CATALOG_INDEX_IMAGE: ...`. That instant is what
# a floating tag is resolved against, so it is worth keeping.
LINE_TIME = re.compile(r"^\[(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)\]")


def _line_time(text: str, position: int) -> str | None:
    """Return the timestamp of the log line that contains *position*, if any."""
    line_start = text.rfind("\n", 0, position) + 1
    match = LINE_TIME.match(text[line_start:])
    return match.group(1) if match else None


def _observation(
    component: str,
    kind: str,
    value: str,
    source: str,
    ref: str = "",
    time: str | None = None,
) -> dict:
    return {
        "component": component,
        "kind": kind,
        "value": value,
        "ref": ref,
        "source": source,
        "time": time,
    }


def _dedupe(observations: list[dict]) -> list[dict]:
    seen: set[tuple[str, str, str, str]] = set()
    unique = []
    for observation in observations:
        key = (
            observation["component"],
            observation["kind"],
            observation["value"],
            observation.get("time") or "",
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(observation)
    return unique


def parse_step_log(text: str) -> dict:
    """Extract build evidence from an rhdh or overlays step build log.

    Every pattern here was read off a real run; the log is the only place that
    says which digest and which chart a job actually deployed.
    """
    observations: list[dict] = []
    for component, pattern in LOG_PATTERNS:
        for match in pattern.finditer(text):
            groups = match.groupdict()
            when = _line_time(text, match.start())
            if component == "chart":
                observations.append(
                    _observation(component, "version", groups["version"].strip(), "log", time=when)
                )
                continue
            if component == "operator":
                value = groups["value"]
                parsed = IMAGE_REF_RE.search(value)
                if parsed and parsed.group("digest"):
                    observations.append(
                        _observation(
                            component, "digest", parsed.group("digest"), "log", value, when
                        )
                    )
                elif value.startswith("sha256:"):
                    observations.append(
                        _observation(component, "digest", value, "log", value, when)
                    )
                else:
                    observations.append(_observation(component, "tag", value, "log", value, when))
                continue
            ref = groups.get("ref", "")
            if groups.get("digest"):
                observations.append(
                    _observation(component, "digest", groups["digest"], "log", ref, when)
                )
            elif ref:
                _, _, tag = ref.rpartition(":")
                if tag and "/" not in tag:
                    observations.append(_observation(component, "tag", tag, "log", ref, when))

    csv_match = OPERATOR_CSV.search(text)
    return {
        "observations": _dedupe(observations),
        "operator_csv": csv_match.group(1) if csv_match else None,
    }


def observations_from_overrides(overrides: dict) -> list[dict]:
    """Turn Gangway `MULTISTAGE_PARAM_OVERRIDE_*` env vars into evidence.

    A run carrying any of these was requested by a person, and the override
    names the build it was asked to test. That is proof of intent even when the
    step has not produced a log yet.
    """
    observations: list[dict] = []
    tag = overrides.get("MULTISTAGE_PARAM_OVERRIDE_TAG_NAME")
    if tag:
        observations.append(_observation("hub", "tag", tag.strip(), "override:TAG_NAME"))
    chart = overrides.get("MULTISTAGE_PARAM_OVERRIDE_CHART_VERSION")
    if chart:
        observations.append(
            _observation("chart", "version", chart.strip(), "override:CHART_VERSION")
        )
    index = overrides.get("MULTISTAGE_PARAM_OVERRIDE_CATALOG_INDEX_IMAGE")
    if index:
        index = index.strip()
        if "@sha256:" in index:
            observations.append(
                _observation("catalog-index", "digest", index.rsplit("@", 1)[1], "override", index)
            )
        elif ":" in index:
            observations.append(
                _observation("catalog-index", "tag", index.rpartition(":")[2], "override", index)
            )
    return observations


# --- Classification (pure) ---

STATE_RANK = {"rc": 3, "newer": 2, "older": 1, "unknown": 0}


def build_number(value: str | None, stream: str) -> int | None:
    """Return the build number of a stream tag or chart version, or None."""
    if not value:
        return None
    match = re.fullmatch(rf"{re.escape(stream)}-(\d+)(?:-CI)?", value.strip())
    return int(match.group(1)) if match else None


def compare_build(observed: str | None, announced: str | None, stream: str) -> str:
    """Compare an observed tag or chart version with the announced one."""
    if not observed or not announced:
        return "unknown"
    if observed.strip() == announced.strip():
        return "rc"
    observed_build = build_number(observed, stream)
    announced_build = build_number(announced, stream)
    if observed_build is None or announced_build is None:
        return "unknown"
    if observed_build == announced_build:
        return "rc"
    return "newer" if observed_build > announced_build else "older"


def classify_observation(
    observation: dict,
    announcement: dict,
    digest_sets: dict,
    build_lookup,
    tag_resolver=None,
    window: tuple[datetime.datetime, datetime.datetime] | None = None,
) -> tuple[str, dict]:
    """Classify one observation as rc, newer, older, or unknown.

    A tag with no build number (`2.1`, `next`) names no build, so it is resolved
    through the tag's Quay history at the instant the log line was written. The
    returned observation carries that digest and says where it came from.
    """
    observation = dict(observation)
    component = observation["component"]
    stream = announcement["stream"]
    announced = dict(announcement.get("components", {}).get(component) or {})
    if component == "chart":
        announced = dict(announcement.get("chart") or {})

    if observation["kind"] == "tag" and tag_resolver is not None and window is not None:
        if build_number(observation["value"], stream) is None:
            repository = observation_repository(observation, announcement)
            moment = _optional_time(observation.get("time")) or window[0]
            resolved = tag_resolver(
                repository,
                observation["value"],
                moment,
                observation.get("time") is not None,
                window,
            )
            if resolved is None:
                return "unknown", observation
            observation["resolved_from"] = "tag-history"
            observation["tag"] = observation["value"]
            observation["digest"] = resolved
            observation["kind"] = "digest"
            observation["value"] = resolved

    if observation["kind"] == "digest":
        digests = set(digest_sets.get(component) or [])
        if observation["value"] in digests:
            return "rc", observation
        if build_lookup is None:
            return "unknown", observation
        observed_build = build_lookup(announced.get("repository"), observation["value"], stream)
        announced_value = announced.get("tag") or announced.get("version")
        expected = build_number(announced_value, stream)
        if observed_build is None or expected is None:
            return "unknown", observation
        if observed_build == expected:
            return "rc", observation
        return ("newer" if observed_build > expected else "older"), observation

    announced_value = announced.get("version") if observation["kind"] == "version" else None
    if announced_value is None:
        announced_value = announced.get("tag")
    return compare_build(observation["value"], announced_value, stream), observation


def observation_repository(observation: dict, announcement: dict) -> str | None:
    """Return the Quay repository a floating tag belongs to."""
    ref = observation.get("ref") or ""
    if ref:
        # The ref may carry a tag or a digest; the repository is the path part.
        match = IMAGE_REF_RE.search(ref)
        if match:
            _, repository = _split_ref(match.group("ref"))
            return repository
    announced = announcement.get("components", {}).get(observation["component"]) or {}
    return announced.get("repository")


def tag_history_digest(
    history: list[dict],
    tag: str,
    moment: datetime.datetime,
    precise: bool,
    window: tuple[datetime.datetime, datetime.datetime],
) -> dict:
    """Return the digest a floating tag pointed at *moment*, or why it cannot.

    The tag history is the list of intervals the tag has pointed at each digest.
    With a log timestamp the interval is authoritative. With only the run start,
    a move anywhere in the run makes the pull time unknown.
    """
    entries = sorted(
        (entry for entry in history if entry.get("name") in (tag, None)),
        key=lambda entry: entry.get("start_ts") or 0,
    )
    if not entries:
        return {"state": "missing", "reason": "no history for this tag"}
    start, end = window
    if not precise and any(
        start.timestamp() < entry["start_ts"] <= end.timestamp() for entry in entries
    ):
        return {"state": "ambiguous", "reason": "the tag moved during the run"}
    for entry in entries:
        started = entry.get("start_ts")
        ended = entry.get("end_ts")
        if started is None:
            continue
        if started <= moment.timestamp() and (ended is None or moment.timestamp() < ended):
            return {"state": "resolved", "digest": entry.get("digest"), "start_ts": started}
    return {"state": "missing", "reason": "the tag had no interval at that instant"}


def classify_components(
    observations: list[dict],
    announcement: dict,
    digest_sets: dict,
    build_lookup,
    tag_resolver=None,
    window: tuple[datetime.datetime, datetime.datetime] | None = None,
) -> dict:
    """Group observations per component and take the strongest state of each.

    A matching digest is proof; a stale line elsewhere in the same log does not
    cancel it. Contradictions stay visible because every observation is kept.
    """
    components: dict[str, dict] = {}
    for observation in observations:
        state, classified = classify_observation(
            observation,
            announcement,
            digest_sets,
            build_lookup,
            tag_resolver,
            window,
        )
        entry = components.setdefault(classified["component"], {"state": "unknown", "evidence": []})
        entry["evidence"].append({**classified, "state": state})
        if STATE_RANK[state] > STATE_RANK[entry["state"]]:
            entry["state"] = state
    return components


def required_components(repo_key: str, short_name: str) -> tuple[str, ...]:
    """Components a job must prove before its run counts as RC coverage."""
    operator = "operator" in short_name
    if repo_key == "overlays":
        return ("catalog-index", "operator") if operator else ("chart", "catalog-index")
    if operator:
        return ("hub", "catalog-index", "operator")
    return ("hub", "catalog-index", "chart")


def run_verdict(components: dict, required: tuple[str, ...], result: str) -> str:
    """Reduce one run to a single verdict.

    `rc`, `newer`, and `older` all describe a complete picture, so a run missing
    evidence for a required component can be neither: it is `partial` at best,
    and `unverified` when nothing it did have identified a build.
    """
    if (result or "").upper() in {"", "PENDING"}:
        return "running"
    states = {name: entry["state"] for name, entry in components.items()}
    values = set(states.values())
    missing = [name for name in required if name not in states]
    if not values:
        return "unverified"
    if missing:
        return "partial" if values & {"rc", "newer", "older"} else "unverified"
    if values <= {"rc"}:
        return "rc"
    if values <= {"unknown"}:
        return "unverified"
    if values <= {"older"}:
        return "older"
    if values <= {"newer", "rc"} and "newer" in values:
        return "newer"
    return "partial"


def best_run(runs: list[dict]) -> dict | None:
    """Pick the run that proves the most about this candidate."""
    if not runs:
        return None
    return max(runs, key=lambda run: (VERDICT_RANK[run["verdict"]], run["started"]))


# --- Required jobs and plan (pure) ---

Z_STREAM_JOBS = (
    "e2e-ocp-helm-nightly",
    "e2e-ocp-operator-nightly",
    "e2e-ocp-helm-upgrade-nightly",
)
Z_STREAM_OVERLAY_JOBS = ("e2e-ocp-helm-nightly", "e2e-ocp-operator-nightly")
# AKS and EKS are interchangeable for coverage: a flake on one cloud is covered
# by a green run on the other, so each group needs one member, not both.
K8S_GROUPS = (
    ("k8s-helm", ("e2e-aks-helm-nightly", "e2e-eks-helm-nightly"), "e2e-aks-helm-nightly"),
    (
        "k8s-operator",
        ("e2e-aks-operator-nightly", "e2e-eks-operator-nightly"),
        "e2e-eks-operator-nightly",
    ),
)
SHARED_CLUSTER = ("gke", "osd-gcp")


def required_jobs(kind: str, configured: dict) -> list[dict]:
    """Return the required job set for a stream.

    A y-stream ships every platform, so every configured nightly on the branch
    is required. A z-stream is a fix release: the OCP Helm, Operator, and
    upgrade chains plus one run on managed Kubernetes are enough.
    """
    requirements: list[dict] = []

    def job(repo_key: str, short: str) -> dict:
        return {
            "name": short,
            "members": [short],
            "default": short,
            "repo": REPOS[repo_key],
            "repo_key": repo_key,
            "group": False,
        }

    if kind == "y-stream":
        for repo_key in ("rhdh", "overlays"):
            for short in configured.get(repo_key, []):
                requirements.append(job(repo_key, short))
        return requirements

    for short in Z_STREAM_JOBS:
        if short in configured.get("rhdh", []):
            requirements.append(job("rhdh", short))
    for short in Z_STREAM_OVERLAY_JOBS:
        if short in configured.get("overlays", []):
            requirements.append(job("overlays", short))
    for name, members, default in K8S_GROUPS:
        present = [member for member in members if member in configured.get("rhdh", [])]
        if not present:
            continue
        requirements.append(
            {
                "name": name,
                "members": present,
                "default": default if default in present else present[0],
                "repo": RHDH_REPO,
                "repo_key": "rhdh",
                "group": True,
            }
        )
    return requirements


def full_job_name(repo: str, branch: str, short: str) -> str:
    """Return the ProwJob name for a repository, branch, and test name."""
    return f"periodic-ci-{repo.replace('/', '-')}-{branch}-{short}"


def is_shared_cluster(short: str) -> bool:
    """GKE and OSD-GCP each run on one shared cluster; never two at once."""
    return any(marker in short for marker in SHARED_CLUSTER)


def trigger_inputs(announcement: dict, requirement: dict, short: str) -> dict:
    """Return the /rhdh-prow-trigger flags that pin this candidate.

    Operator jobs cannot be pinned to the RC operator build: they install the
    newest `-v x.y` IIB and only the hub image override applies. Say so instead
    of printing a flag that does nothing. Every value is checked against the
    shape a real build has before it reaches a command, and quoted after that:
    the announcement is pasted text, and a typo must not become shell input.
    """
    job = full_job_name(requirement["repo"], announcement["branch"], short)
    hub = announcement.get("components", {}).get("hub") or {}
    index = announcement.get("components", {}).get("catalog-index") or {}
    chart = announcement.get("chart") or {}
    args = ["--job", job]
    warnings: list[str] = []

    def checked(flag: str, value: str | None, pattern: re.Pattern) -> None:
        if not value:
            return
        if not pattern.fullmatch(value):
            warnings.append(f"{flag} {value!r} is not a build value; it was not printed")
            return
        args.extend([flag, value])

    index_ref = None
    if index.get("tag") and index.get("registry") and index.get("repository"):
        if TAG_RE.fullmatch(index["tag"]):
            index_ref = f"{index['registry']}/{index['repository']}:{index['tag']}"
        else:
            warnings.append(f"catalog index tag {index['tag']!r} is not a build value")
    if requirement["repo"] == RHDH_REPO:
        if hub.get("repository") and hub.get("tag"):
            args.extend(["--image-repo", hub["repository"]])
            checked("--tag", hub["tag"], TAG_RE)
        if index_ref:
            args.extend(["--catalog-index-image", index_ref])
        if "operator" not in short:
            checked("--chart-version", chart.get("version"), CHART_VERSION_RE)
    elif index_ref:
        args.extend(["--catalog-index-image", index_ref])

    return {
        "job": job,
        "args": args,
        "command": shlex.join(["/rhdh-prow-trigger", *args]),
        "warnings": warnings,
        "shared_cluster": is_shared_cluster(short),
        "note": (
            "Operator jobs install the newest -v x.y IIB; only the hub image is pinned."
            if "operator" in short
            else None
        ),
    }


def plan(announcement: dict, scan: dict) -> dict:
    """Compare the required job set with what actually ran."""
    configured = scan.get("configured") or {}
    by_key = {(entry["repo"], entry["name"]): entry for entry in scan.get("jobs", [])}
    requirements = required_jobs(announcement["kind"], configured)
    problems = list(scan.get("problems") or [])
    if not scan.get("jobs"):
        problems.append(
            "the scan reported no jobs, so nothing can be called covered; "
            "check that the branch is configured in Prow and re-run the scan"
        )
    if not requirements:
        problems.append("no required job could be derived from the scan's configured-job list")

    rows: list[dict] = []
    for requirement in requirements:
        entries = [
            by_key.get((REPOS[requirement["repo_key"]], member))
            for member in requirement["members"]
        ]
        entries = [entry for entry in entries if entry]
        candidates = [(entry, entry["best_run"]) for entry in entries if entry.get("best_run")]
        candidates.sort(
            key=lambda pair: (
                VERDICT_RANK[pair[1]["verdict"]],
                pair[1]["result"] == "SUCCESS",
            ),
            reverse=True,
        )
        chosen = candidates[0] if candidates else None
        if chosen is None:
            status = "missing"
            reason = "no run since the window opened"
        elif chosen[1]["verdict"] == "rc" and chosen[1]["result"] == "SUCCESS":
            status = "ok"
            reason = "an RC run passed"
        elif chosen[1]["verdict"] == "partial" and chosen[1]["result"] == "SUCCESS":
            status = "partial-only"
            reason = "only a partial RC run passed; confirm the unverified component"
        else:
            status = "missing"
            reason = f"best run is {chosen[1]['verdict']} ({chosen[1]['result']})"
        running = next(
            (
                run
                for entry in entries
                for run in entry.get("runs", [])
                if run["verdict"] == "running"
            ),
            None,
        )
        if running is not None:
            reason = f"{reason}; a run is in flight: {running['url']}"
        target = requirement["default"]
        rows.append(
            {
                "name": requirement["name"],
                "group": requirement["group"],
                "members": requirement["members"],
                "repo": requirement["repo"],
                "status": status,
                "reason": reason,
                "run": (
                    {
                        "id": chosen[1]["id"],
                        "result": chosen[1]["result"],
                        "verdict": chosen[1]["verdict"],
                        "url": chosen[1]["url"],
                        "started": chosen[1]["started"],
                    }
                    if chosen
                    else None
                ),
                "trigger": trigger_inputs(announcement, requirement, target),
            }
        )

    return {
        "version": announcement["version"],
        "kind": announcement["kind"],
        "branch": announcement["branch"],
        "required": rows,
        "gaps": [row for row in rows if row["status"] != "ok"],
        "problems": problems,
        # Fail closed: an empty plan is not a pass.
        "ok": bool(rows) and not problems and all(row["status"] == "ok" for row in rows),
    }


# --- GitHub sanity parsing (pure) ---

SANITY_STATUS = re.compile(r"### Release plugin sanity: (?P<status>passed|failed)")
SANITY_FIELD = re.compile(
    r"(?m)^- (?P<field>Chart|Image|Catalog index):[ \t]*`?(?P<value>[^`\n]+?)`?[ \t]*$"
)


def parse_release_sanity_comments(comments: list[dict]) -> list[dict]:
    """Parse `/sanity` result comments, newest first."""
    results = []
    for comment in comments:
        body = comment.get("body") or ""
        status = SANITY_STATUS.search(body)
        if status is None:
            continue
        fields = {
            match.group("field").lower(): match.group("value").strip()
            for match in SANITY_FIELD.finditer(body)
        }
        results.append(
            {
                "status": status.group("status"),
                "chart": fields.get("chart"),
                "image": fields.get("image"),
                "catalog_index": fields.get("catalog index"),
                "created_at": comment.get("created_at"),
                "url": comment.get("html_url"),
            }
        )
    results.sort(key=lambda result: result["created_at"] or "", reverse=True)
    return results


def release_sanity_result(
    results: list[dict], chart_version: str | None, digest_sets: dict
) -> dict:
    """Find the newest release-sanity result for this chart and compare digests.

    A result that names the image without a digest proves nothing either way, so
    it is `unknown`, not a mismatch.
    """
    if chart_version is None:
        return {"status": "unknown", "reason": "the announcement carries no chart build"}
    for result in results:
        if result["chart"] != chart_version:
            continue
        image_digest = (result.get("image") or "").rpartition("@")[2]
        index_digest = (result.get("catalog_index") or "").rpartition("@")[2]
        if not INDEX_DIGEST_RE.fullmatch(image_digest) or not INDEX_DIGEST_RE.fullmatch(
            index_digest
        ):
            return {
                **result,
                "status": "unknown",
                "reason": "the result comment names the images without digests",
            }
        image_match = image_digest in set(digest_sets.get("hub") or [])
        index_match = index_digest in set(digest_sets.get("catalog-index") or [])
        return {
            **result,
            "image_matches": image_match,
            "catalog_index_matches": index_match,
            "status": result["status"] if (image_match and index_match) else "mismatch",
        }
    return {"status": "not-run", "reason": f"no /sanity result comment for chart {chart_version}"}


def parse_catalog_index_sanity_log(text: str) -> dict:
    """Extract the index image and digest a catalog-index-sanity run used."""
    digests = INDEX_DIGEST_RE.findall(text)
    summary = re.search(
        r"Catalog index: `?(?P<image>\S+?)`? @ `?(?P<digest>sha256:[0-9a-f]{64})`?", text
    )
    return {
        "image": summary.group("image") if summary else None,
        "digest": summary.group("digest") if summary else None,
        "digests": sorted(set(digests)),
        "images": sorted(
            {
                line.split("IMAGE:", 1)[1].strip()
                for line in text.splitlines()
                if "IMAGE:" in line and "quay.io/" in line
            }
        ),
    }


def catalog_index_sanity_result(runs: list[dict], digest_sets: dict) -> dict:
    """Decide whether any run proved the announced catalog index."""
    announced = set(digest_sets.get("catalog-index") or [])
    best = {"status": "not-run", "runs": runs}
    for run in runs:
        if run.get("digest") and run["digest"] in announced:
            return {**best, "status": "verified", "evidence": run}
        if any(
            image.endswith(f"@sha256:{digest.split(':', 1)[1]}")
            for image in run.get("images", [])
            for digest in announced
        ):
            return {**best, "status": "image-only", "evidence": run}
        if run.get("images"):
            best["status"] = "image-only"
            best.setdefault("evidence", run)
    return best


# --- HTTP plumbing ---


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow redirects without carrying a registry token to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102 - stdlib hook
        new_request = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_request is not None:
            old_host = urllib.parse.urlsplit(req.full_url).netloc
            new_host = urllib.parse.urlsplit(newurl).netloc
            if old_host != new_host:
                new_request.remove_header("Authorization")
        return new_request


OPENER = urllib.request.build_opener(_SafeRedirectHandler())


def _bounded(body: bytes) -> bytes:
    """Keep the head and the tail of an oversized body."""
    if len(body) <= MAX_RESPONSE_BYTES:
        return body
    half = MAX_RESPONSE_BYTES // 2
    return (
        body[:half]
        + b"\n[... truncated by rc_verify: response exceeded the size cap ...]\n"
        + body[-half:]
    )


def http_get(
    url: str, headers: dict | None = None, timeout: int = DEFAULT_TIMEOUT
) -> tuple[int, dict, bytes]:
    """GET a URL and return status, headers, and body without raising for 4xx."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with OPENER.open(request, timeout=timeout) as response:
            return response.status, dict(response.headers), _bounded(response.read())
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers or {}), _bounded(error.read() or b"")
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as error:
        raise RcVerifyError(f"GET {url} failed: {error}") from error


MANIFEST_ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)


class Quay:
    """Anonymous Quay registry v2 client with a per-run cache."""

    def __init__(self, timeout: int = DEFAULT_TIMEOUT) -> None:
        self.timeout = timeout
        self._tokens: dict[str, str] = {}
        self._tags: dict[tuple[str, str], list[dict]] = {}
        self._history: dict[tuple[str, str], list[dict]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _json(body: bytes, what: str) -> dict:
        """Parse a registry response, naming what failed."""
        try:
            document = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as error:
            raise RcVerifyError(f"Quay returned unreadable JSON for {what}: {error}") from error
        if not isinstance(document, dict):
            raise RcVerifyError(f"Quay returned an unexpected document for {what}")
        return document

    def token(self, repository: str) -> str:
        with self._lock:
            if repository in self._tokens:
                return self._tokens[repository]
        query = urllib.parse.urlencode(
            {"service": "quay.io", "scope": f"repository:{repository}:pull"}
        )
        status, _, body = http_get(f"{QUAY}/v2/auth?{query}", timeout=self.timeout)
        if status != 200:
            raise RcVerifyError(f"Quay token request failed for {repository}: HTTP {status}")
        token = self._json(body, f"token for {repository}").get("token", "")
        with self._lock:
            self._tokens[repository] = token
        return token

    def manifest(self, repository: str, reference: str) -> dict:
        """Fetch a manifest or index by tag or digest."""
        status, headers, body = http_get(
            f"{QUAY}/v2/{repository}/manifests/{reference}",
            headers={
                "Authorization": f"Bearer {self.token(repository)}",
                "Accept": MANIFEST_ACCEPT,
            },
            timeout=self.timeout,
        )
        digest = headers.get("Docker-Content-Digest") or headers.get("docker-content-digest")
        if status == 404:
            return {"status": 404, "digest": None, "media_type": None, "body": None}
        if status != 200:
            raise RcVerifyError(f"Quay manifest {repository}:{reference} returned HTTP {status}")
        document = self._json(body, f"{repository}:{reference}")
        return {
            "status": 200,
            "digest": digest,
            "media_type": document.get("mediaType") or headers.get("Content-Type"),
            "body": document,
        }

    def children(self, manifest: dict) -> list[dict]:
        """Return the per-platform children of an index, or an empty list."""
        body = manifest.get("body") or {}
        return [
            {"digest": child.get("digest"), "platform": child.get("platform") or {}}
            for child in body.get("manifests") or []
        ]

    def blob(self, repository: str, digest: str) -> bytes:
        status, _, body = http_get(
            f"{QUAY}/v2/{repository}/blobs/{digest}",
            headers={"Authorization": f"Bearer {self.token(repository)}"},
            timeout=self.timeout,
        )
        if status != 200:
            raise RcVerifyError(f"Quay blob {repository}@{digest} returned HTTP {status}")
        return body

    def tags(self, repository: str, like: str) -> list[dict]:
        """Return active tags whose name contains *like*, with their digests."""
        key = (repository, like)
        with self._lock:
            if key in self._tags:
                return self._tags[key]
        query = urllib.parse.urlencode(
            {"limit": 100, "onlyActiveTags": "true", "filter_tag_name": f"like:{like}"}
        )
        status, _, body = http_get(
            f"{QUAY}/api/v1/repository/{repository}/tag/?{query}", timeout=self.timeout
        )
        if status != 200:
            raise RcVerifyError(f"Quay tag list for {repository} returned HTTP {status}")
        document = self._json(body, f"tag list for {repository}")
        tags = [
            {"name": tag.get("name", ""), "digest": tag.get("manifest_digest", "")}
            for tag in document.get("tags") or []
            if isinstance(tag, dict)
        ]
        with self._lock:
            self._tags[key] = tags
        return tags

    def tag_history(self, repository: str, tag: str) -> list[dict]:
        """Return every interval a floating tag has pointed at a digest.

        Quay keeps the history: each entry carries `manifest_digest`, `start_ts`,
        and an `end_ts` that is null while the tag still points there. That is
        how a run that logged only `plugin-catalog-index:2.1` can still be
        traced to the digest it actually pulled.
        """
        key = (repository, tag)
        with self._lock:
            if key in self._history:
                return self._history[key]
        query = urllib.parse.urlencode(
            {"specificTag": tag, "onlyActiveTags": "false", "limit": 100}
        )
        status, _, body = http_get(
            f"{QUAY}/api/v1/repository/{repository}/tag/?{query}", timeout=self.timeout
        )
        if status != 200:
            raise RcVerifyError(f"Quay tag history for {repository}:{tag} returned HTTP {status}")
        document = self._json(body, f"tag history for {repository}:{tag}")
        entries = []
        for entry in document.get("tags") or []:
            if not isinstance(entry, dict):
                continue
            started = entry.get("start_ts")
            ended = entry.get("end_ts")
            if not isinstance(started, int):
                continue
            entries.append(
                {
                    "name": entry.get("name") or tag,
                    "digest": entry.get("manifest_digest") or "",
                    "start_ts": started,
                    "end_ts": ended if isinstance(ended, int) else None,
                }
            )
        entries.sort(key=lambda entry: entry["start_ts"])
        with self._lock:
            self._history[key] = entries
        return entries


def quay_build_lookup(quay: Quay):
    """Return a callable mapping a digest to its same-stream build number."""

    def lookup(repository: str | None, digest: str, stream: str) -> int | None:
        if not repository or not digest:
            return None
        try:
            tags = quay.tags(repository, f"{stream}-")
        except RcVerifyError:
            return None
        builds = [
            build_number(tag["name"], stream)
            for tag in tags
            if tag["digest"] == digest and build_number(tag["name"], stream) is not None
        ]
        return max(builds) if builds else None

    return lookup


def quay_tag_resolver(quay: Quay):
    """Return a callable that resolves a floating tag at an instant, or None."""

    def resolve(
        repository: str | None,
        tag: str,
        moment: datetime.datetime,
        precise: bool,
        window: tuple[datetime.datetime, datetime.datetime],
    ) -> str | None:
        if not repository:
            return None
        try:
            history = quay.tag_history(repository, tag)
        except RcVerifyError as error:
            print(f"[WARN] tag history for {repository}:{tag}: {error}", file=sys.stderr)
            return None
        resolved = tag_history_digest(history, tag, moment, precise, window)
        if resolved["state"] != "resolved" or not resolved.get("digest"):
            return None
        return resolved["digest"]

    return resolve


def helm_chart_values(quay: Quay, repository: str, manifest: dict) -> tuple[str, str] | None:
    """Return (values.yaml text, layer digest) for a Helm OCI manifest, or None."""
    layers = (manifest.get("body") or {}).get("layers") or []
    layer = next(
        (
            item
            for item in layers
            if item.get("mediaType") == "application/vnd.cncf.helm.chart.content.v1.tar+gzip"
        ),
        None,
    )
    if layer is None:
        return None
    data = quay.blob(repository, layer["digest"])
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        members = [
            member
            for member in archive.getmembers()
            if member.name.endswith("/values.yaml") and member.name.count("/") == 1
        ]
        if not members:
            return None
        extracted = archive.extractfile(members[0])
        if extracted is None:
            return None
        return extracted.read().decode("utf-8", "replace"), layer["digest"]


def _yaml_scalar(value: str) -> str:
    """Strip quotes and an inline comment from a scalar value."""
    value = value.strip()
    if " " in value and " #" in value:
        value = value.split(" #", 1)[0].strip()
    return value.strip("'\"")


def parse_chart_catalog_index(values: str) -> dict | None:
    """Extract the catalog index image the chart pins, without a YAML library.

    2.x nests it at `catalogIndex.image.{registry,repository,tag,digest}`. 1.x
    nests the same keys under `global:` and encodes the digest as the tag, with
    the repository ending in `@sha256`. Both shapes are read as text.
    """
    lines = values.splitlines()
    for index, line in enumerate(lines):
        if not re.match(r"^[ \t]*catalogIndex:[ \t]*$", line):
            continue
        base_indent = len(line) - len(line.lstrip())
        image_indent = None
        image: dict = {}
        for candidate in lines[index + 1 :]:
            if candidate.strip() and (len(candidate) - len(candidate.lstrip())) <= base_indent:
                break
            image_match = re.match(r"^(?P<indent>[ \t]+)image:[ \t]*$", candidate)
            if image_match and image_indent is None:
                image_indent = len(image_match.group("indent"))
                continue
            if image_indent is None:
                continue
            if candidate.strip() and (len(candidate) - len(candidate.lstrip())) <= image_indent:
                break
            field = re.match(
                r"^[ \t]+(?P<key>registry|repository|tag|digest):[ \t]*(?P<value>.*)$", candidate
            )
            if field:
                image[field.group("key")] = _yaml_scalar(field.group("value"))
        if not image:
            continue
        repository = image.get("repository", "")
        tag = image.get("tag", "")
        digest = image.get("digest") or ""
        if not digest and repository.endswith("@sha256") and re.fullmatch(r"[0-9a-f]{64}", tag):
            digest = f"sha256:{tag}"
        elif not digest and "@sha256:" in repository:
            digest = repository.rsplit("@", 1)[1]
        ref = None
        if image.get("registry") and repository:
            ref = f"{image['registry']}/{repository}"
            if tag and not re.fullmatch(r"[0-9a-f]{64}", tag):
                ref = f"{ref}:{tag}"
        return {
            "registry": image.get("registry"),
            "repository": repository,
            "tag": tag or None,
            "digest": digest or None,
            "ref": ref,
        }
    return None


# --- Preflight ---


def resolve_announced(announcement: dict, quay: Quay) -> dict:
    """Resolve every announced image and return the digests a run may match.

    A run can prove itself with the announced manifest-list digest or with the
    per-platform child it actually pulled, so both count as `rc`.
    """
    resolved: dict[str, dict] = {}
    problems: list[str] = []
    for component, image in sorted(announcement.get("components", {}).items()):
        if image.get("registry") != "quay.io":
            continue
        entry: dict = {
            "component": component,
            "ref": image.get("ref"),
            "tag": image.get("tag"),
            "announced_digest": image.get("digest"),
            "resolved_digest": None,
            "state": "unknown",
            "children": [],
        }
        try:
            manifest = quay.manifest(image["repository"], image["tag"])
            entry["resolved_digest"] = manifest["digest"]
            entry["children"] = [child["digest"] for child in quay.children(manifest)]
            if manifest["status"] == 404:
                entry["state"] = "missing"
                problems.append(f"{image['repository']}:{image['tag']} does not exist in Quay")
            elif not image.get("digest"):
                entry["state"] = "unknown"
                problems.append(f"{component}: the announcement carries no digest to compare")
            elif manifest["digest"] == image["digest"]:
                entry["state"] = "match"
            else:
                announced = quay.manifest(image["repository"], image["digest"])
                if announced["status"] == 200:
                    entry["state"] = "tag-moved"
                    entry["announced_children"] = [
                        child["digest"] for child in quay.children(announced)
                    ]
                    problems.append(
                        f"{component}: tag {image['tag']} now resolves to {manifest['digest']}, "
                        f"not the announced {image['digest']} (the announced digest still exists)"
                    )
                else:
                    entry["state"] = "mismatch"
                    problems.append(
                        f"{component}: tag {image['tag']} resolves to {manifest['digest']} and "
                        f"the announced {image['digest']} is not in the repository"
                    )
        except RcVerifyError as error:
            entry["state"] = "unknown"
            problems.append(f"{component}: {error}")
        entry["digests"] = sorted(
            {
                digest
                for digest in (
                    [image.get("digest"), entry.get("resolved_digest")]
                    + entry.get("children", [])
                    + entry.get("announced_children", [])
                )
                if digest
            }
        )
        resolved[component] = entry
    return {"components": resolved, "problems": problems}


def preflight(announcement: dict, quay: Quay) -> dict:
    """Check that every announced digest exists and the RC chart pins the RC index."""
    resolution = resolve_announced(announcement, quay)
    problems = list(resolution["problems"])
    chart = announcement.get("chart") or {}
    chart_report: dict = {"version": chart.get("version"), "state": "unknown"}
    components = resolution["components"]
    index_entry = components.get("catalog-index") or {}
    index_digests = set(index_entry.get("digests") or [])

    if chart.get("version"):
        repository = "rhdh/chart"
        try:
            by_tag = quay.manifest(repository, chart["version"])
            chart_report["resolved_digest"] = by_tag["digest"]
            # Values are read from whichever manifest actually carries a Helm
            # chart layer. The tag is what `helm --version` installs, so it wins;
            # the announced digest is the fallback when the tag was rebuilt.
            candidates: list[tuple[str, dict]] = [("tag", by_tag)]
            if by_tag["status"] == 404:
                chart_report["state"] = "missing"
                problems.append(f"chart: tag {chart['version']} does not exist in Quay")
            elif not chart.get("digest"):
                chart_report["state"] = "match"
                problems.append("chart: the announcement carries no chart digest to compare")
            elif by_tag["digest"] == chart["digest"]:
                chart_report["state"] = "match"
            else:
                announced = quay.manifest(repository, chart["digest"])
                if announced["status"] == 200:
                    chart_report["state"] = "tag-moved"
                    candidates.append(("announced", announced))
                    for child in quay.children(announced):
                        child_manifest = quay.manifest(repository, child["digest"])
                        if child_manifest["status"] == 200:
                            candidates.append(("announced-child", child_manifest))
                    problems.append(
                        f"chart: tag {chart['version']} now resolves to {by_tag['digest']}, "
                        f"not the announced {chart['digest']} (the announced digest still exists)"
                    )
                else:
                    chart_report["state"] = "mismatch"
                    problems.append(
                        f"chart: tag {chart['version']} resolves to {by_tag['digest']} and the "
                        f"announced {chart['digest']} is not in the repository"
                    )

            values = None
            for source, candidate in candidates:
                values = helm_chart_values(quay, repository, candidate)
                if values is not None:
                    chart_report["values_source"] = source
                    break
            if values is None:
                chart_report["catalog_index"] = None
                problems.append(f"chart: {chart['version']} carries no Helm chart layer")
            else:
                values_text, layer_digest = values
                chart_report["layer_digest"] = layer_digest
                pinned = parse_chart_catalog_index(values_text)
                chart_report["catalog_index"] = pinned
                if pinned is None:
                    problems.append("chart: no catalogIndex block found in values.yaml")
                elif not pinned.get("digest"):
                    problems.append(
                        "chart: catalogIndex carries no digest; the index is only tagged"
                    )
                elif index_digests and pinned["digest"] in index_digests:
                    chart_report["pins_announced_index"] = True
                elif index_digests:
                    chart_report["pins_announced_index"] = False
                    problems.append(
                        f"chart: pins catalog index {pinned.get('ref') or pinned['digest']}, not the "
                        "announced index; every Helm run would test a different index"
                    )
        except RcVerifyError as error:
            chart_report["state"] = "unknown"
            problems.append(f"chart: {error}")
        except (tarfile.TarError, KeyError, ValueError) as error:
            chart_report["state"] = "unknown"
            problems.append(f"chart: unreadable chart archive ({error})")
    else:
        # No chart line at all: nothing to compare, so the gap is reported rather
        # than quietly passing as "ok".
        chart_report["state"] = "not-announced"
        problems.append(
            "chart: the announcement carries no chart build; the chart and its index pin "
            "cannot be checked"
        )

    blocking = [
        entry for entry in components.values() if entry["state"] not in {"match", "tag-moved"}
    ]
    # An unverifiable chart is not a pass: `ok` means everything the announcement
    # named was checked and agrees. A pin that cannot be read is reported but does
    # not block on its own.
    pins = chart_report.get("pins_announced_index")
    chart_ok = chart_report["state"] in {"match", "tag-moved"} and pins is not False
    return {
        "version": announcement["version"],
        "branch": announcement["branch"],
        "ok": not blocking and bool(chart_ok),
        "components": components,
        "chart": chart_report,
        "problems": problems,
    }


def announced_digest_sets(announcement: dict, quay: Quay) -> dict:
    """Return every digest a run may legitimately match, per component."""
    sets: dict[str, list[str]] = {}
    for component, image in announcement.get("components", {}).items():
        if image.get("registry") != "quay.io" or not image.get("digest"):
            continue
        digests = [image["digest"]]
        try:
            manifest = quay.manifest(image["repository"], image["digest"])
            if manifest["status"] == 200:
                digests += [child["digest"] for child in quay.children(manifest)]
        except RcVerifyError as error:
            # A digest that cannot be expanded still counts as the announced one;
            # the child digests only widen what a run may prove.
            print(f"[WARN] {component}: {error}", file=sys.stderr)
        sets[component] = sorted({digest for digest in digests if digest})
    return sets


# --- Prow and GCS ---


def json_array_after(text: str, marker: str) -> list:
    """Read the first JSON array that follows *marker*, tolerating any tail."""
    start = text.find(marker)
    if start == -1:
        return []
    start = text.find("[", start)
    if start == -1:
        return []
    depth = 0
    in_string = False
    escaped = False
    for position in range(start, len(text)):
        character = text[position]
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character == "[":
            depth += 1
        elif character == "]":
            depth -= 1
            if depth == 0:
                try:
                    document = json.loads(text[start : position + 1])
                except ValueError as error:
                    raise RcVerifyError(f"unreadable {marker} array: {error}") from error
                if not isinstance(document, list):
                    raise RcVerifyError(f"the {marker} value is not an array")
                return document
    return []


def job_test_name(job: str) -> str | None:
    """Return the test suffix of a ProwJob name, e.g. `e2e-ocp-helm-nightly`."""
    match = re.search(r"-(?:main|release-\d+\.\d+)-(e2e-.+)$", job)
    return match.group(1) if match else None


def job_short_name(job: str) -> str:
    """Return the test name a configured job list is keyed by."""
    return job_test_name(job) or job.rsplit("-nightly", 1)[0]


class Prow:
    """Read-only Prow job history and step logs from the public results bucket."""

    def __init__(self, timeout: int = DEFAULT_TIMEOUT) -> None:
        self.timeout = timeout

    def configured_jobs(self, repo: str) -> list[str]:
        status, _, body = http_get(f"{PROW}/configured-jobs/{repo}", timeout=self.timeout)
        if status != 200:
            raise RcVerifyError(f"Prow configured-jobs page for {repo} returned HTTP {status}")
        names = re.findall(
            r'"name"\s*:\s*"(periodic-ci-[^"]*-nightly)"', body.decode("utf-8", "replace")
        )
        return sorted(set(names))

    def job_history(self, job: str) -> list[dict]:
        url = f"{PROW}/job-history/gs/{RESULTS_BUCKET}/logs/{job}"
        status, _, body = http_get(url, timeout=self.timeout)
        if status != 200:
            raise RcVerifyError(f"Prow job history for {job} returned HTTP {status}")
        builds = json_array_after(body.decode("utf-8", "replace"), "allBuilds")
        runs = []
        for build in builds:
            if not isinstance(build, dict) or build.get("ID") is None:
                continue
            duration = build.get("Duration")
            runs.append(
                {
                    "id": str(build.get("ID")),
                    "started": build.get("Started") or "",
                    "duration": duration if isinstance(duration, int) else 0,
                    "result": build.get("Result") or "",
                    "url": f"{PROW}{build.get('SpyglassLink')}"
                    if build.get("SpyglassLink")
                    else f"{PROW}/view/gs/{RESULTS_BUCKET}/logs/{job}/{build.get('ID')}",
                }
            )
        return runs

    def prowjob(self, job: str, run_id: str) -> dict:
        url = f"{GCS}/{RESULTS_BUCKET}/logs/{job}/{run_id}/prowjob.json"
        status, _, body = http_get(url, timeout=self.timeout)
        if status != 200:
            return {}
        try:
            document = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return document if isinstance(document, dict) else {}

    def step_log(self, job: str, run_id: str) -> str | None:
        test = job_test_name(job)
        if test is None:
            return None
        prefix = f"logs/{job}/{run_id}/artifacts/{test}/"
        query = urllib.parse.urlencode({"prefix": prefix, "delimiter": "/"})
        status, _, body = http_get(
            f"{GCS}/storage/v1/b/{RESULTS_BUCKET}/o?{query}", timeout=self.timeout
        )
        if status != 200:
            return None
        try:
            document = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        prefixes = (document.get("prefixes") if isinstance(document, dict) else None) or []
        # A cluster job also writes mapt create/destroy, gather, and alert steps.
        # Only the step that drives RHDH logs which images it deployed.
        candidates = [
            item
            for item in prefixes
            if item.rstrip("/").rsplit("/", 1)[-1].startswith("redhat-developer-rhdh-")
            and not any(
                marker in item.rstrip("/").rsplit("/", 1)[-1]
                for marker in ("send-alert", "-mapt-", "gather-")
            )
        ]
        fallback = None
        for candidate in candidates:
            log_status, _, log_body = http_get(
                f"{GCS}/{RESULTS_BUCKET}/{candidate}build-log.txt", timeout=self.timeout
            )
            if log_status != 200:
                continue
            text = log_body.decode("utf-8", "replace")
            fallback = fallback if fallback is not None else text
            if parse_step_log(text)["observations"]:
                return text
        return fallback


def overrides_from_prowjob(prowjob: dict) -> dict:
    """Read the Gangway override env vars out of a ProwJob spec."""
    containers = (prowjob.get("spec") or {}).get("pod_spec", {}).get("containers") or []
    if not containers:
        return {}
    env = containers[0].get("env") or []
    return {
        item["name"]: item.get("value")
        for item in env
        if isinstance(item.get("name"), str)
        and item["name"].startswith("MULTISTAGE_PARAM_OVERRIDE_")
        and item.get("value")
    }


def scan_run(
    announcement: dict,
    *,
    prow: Prow,
    quay: Quay,
    digest_sets: dict,
    build_lookup,
    tag_resolver,
    job: str,
    repo_key: str,
    run: dict,
) -> dict:
    """Collect and classify the evidence of one run."""
    prowjob = prow.prowjob(job, run["id"])
    overrides = overrides_from_prowjob(prowjob)
    log = prow.step_log(job, run["id"])
    parsed = parse_step_log(log) if log else {"observations": [], "operator_csv": None}
    observations = parsed["observations"] + observations_from_overrides(overrides)
    window = run_window(run)
    components = classify_components(
        observations,
        announcement,
        digest_sets,
        build_lookup,
        tag_resolver,
        window,
    )
    verdict = run_verdict(
        components, required_components(repo_key, job_short_name(job)), run["result"]
    )
    return {
        **run,
        "short": job_short_name(job),
        "overrides": overrides,
        "operator_csv": parsed["operator_csv"],
        "components": components,
        "verdict": verdict,
        "has_log": bool(log),
    }


def run_window(run: dict) -> tuple[datetime.datetime, datetime.datetime]:
    """Return [started, finished or now] for a run, used to time tag lookups."""
    start = _parse_time(run["started"])
    duration = run.get("duration") or 0
    if run.get("result", "").upper() in {"", "PENDING"} or not duration:
        end = datetime.datetime.now(datetime.timezone.utc)
    else:
        end = start + datetime.timedelta(seconds=duration / 1_000_000_000)
    return start, max(start, end)


def scan(
    announcement: dict,
    *,
    since: datetime.datetime,
    repo_keys: tuple[str, ...],
    max_runs: int,
    prow: Prow,
    quay: Quay,
) -> dict:
    """Classify the recent nightly runs of every configured job on the branch.

    Fail closed: a repository whose job list cannot be read, or that has no job
    on this branch, is reported as a problem instead of producing an empty plan
    that reads as "nothing to do".
    """
    problems: list[str] = []
    try:
        digest_sets = announced_digest_sets(announcement, quay)
    except RcVerifyError as error:
        digest_sets = {}
        problems.append(f"the announced digests could not be expanded: {error}")
    build_lookup = quay_build_lookup(quay)
    tag_resolver = quay_tag_resolver(quay)

    configured: dict[str, list[str]] = {}
    ranges: list[tuple[str, str, str]] = []
    for repo_key in repo_keys:
        repo = REPOS[repo_key]
        try:
            names = [
                name for name in prow.configured_jobs(repo) if f"-{announcement['branch']}-" in name
            ]
        except RcVerifyError as error:
            names = []
            problems.append(f"{repo}: the configured job list is unreadable: {error}")
        if not names:
            problems.append(f"{repo}: no configured nightly job found for {announcement['branch']}")
        configured[repo_key] = [job_short_name(name) for name in names]
        ranges.extend((repo_key, name, job_short_name(name)) for name in names)

    def collect(target: tuple[str, str, str]) -> dict:
        repo_key, job, short = target
        entry = {"repo": REPOS[repo_key], "repo_key": repo_key, "name": short, "runs": []}
        try:
            history = prow.job_history(job)
            recent = [
                run for run in history if run["started"] and _parse_time(run["started"]) >= since
            ][:max_runs]
        except (RcVerifyError, ValueError) as error:
            entry["error"] = str(error)
            entry["best_run"] = None
            entry["running"] = None
            entry["verdict"] = "unverified"
            return entry
        for run in recent:
            try:
                entry["runs"].append(
                    scan_run(
                        announcement,
                        prow=prow,
                        quay=quay,
                        digest_sets=digest_sets,
                        build_lookup=build_lookup,
                        tag_resolver=tag_resolver,
                        job=job,
                        repo_key=repo_key,
                        run=run,
                    )
                )
            except (RcVerifyError, ValueError, KeyError, TypeError) as error:
                entry["runs"].append(
                    {
                        **run,
                        "short": short,
                        "verdict": "unverified",
                        "components": {},
                        "overrides": {},
                        "error": str(error),
                    }
                )
        best = best_run(entry["runs"])
        entry["best_run"] = best
        if best is None:
            entry["verdict"] = "not-run"
        else:
            entry["verdict"] = best["verdict"]
        entry["running"] = next((run for run in entry["runs"] if run["verdict"] == "running"), None)
        return entry

    with concurrent.futures.ThreadPoolExecutor(max_workers=SCAN_WORKERS) as pool:
        jobs = list(pool.map(collect, ranges))

    jobs.sort(key=lambda entry: (entry["repo_key"], entry["name"]))
    if not jobs:
        problems.append("the scan produced no jobs for any repository")
    for problem in problems:
        print(f"[WARN] {problem}", file=sys.stderr)
    return {
        "version": announcement["version"],
        "branch": announcement["branch"],
        "since": since.isoformat().replace("+00:00", "Z"),
        "configured": configured,
        "digest_sets": digest_sets,
        "jobs": jobs,
        "problems": problems,
    }


def _parse_time(value: str) -> datetime.datetime:
    """Parse an ISO 8601 timestamp into an aware UTC datetime."""
    try:
        parsed = datetime.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (ValueError, AttributeError) as error:
        raise RcVerifyError(f"unreadable timestamp {value!r}: {error}") from error
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def _optional_time(value: str | None) -> datetime.datetime | None:
    """Parse a timestamp that may be absent, returning None when it is unusable."""
    if not value:
        return None
    try:
        return _parse_time(value)
    except RcVerifyError:
        return None


# --- GitHub sanity ---


def gh_available() -> bool:
    """Report whether the gh CLI can be run at all."""
    try:
        subprocess.run(["gh", "--version"], capture_output=True, timeout=DEFAULT_TIMEOUT)
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return False
    return True


def gh(args: list[str], *, timeout: int = 120) -> tuple[int, str]:
    """Run one gh command and return its exit code and stdout."""
    try:
        result = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return 127, "gh is not installed"
    except (OSError, subprocess.SubprocessError) as error:
        return 1, str(error)
    return result.returncode, result.stdout


def gh_json(args: list[str], *, timeout: int = 120):
    """Run a gh command that prints JSON and parse it."""
    code, output = gh(args, timeout=timeout)
    if code != 0:
        return None
    try:
        return json.loads(output)
    except json.JSONDecodeError:
        return None


def stream_below_harness(announcement: dict) -> bool:
    """Report whether this stream predates the release-sanity harness."""
    major, minor = (int(part) for part in announcement["stream"].split("."))
    return (major, minor) < HARNESS_MIN_STREAM


def workflow_available(branch: str) -> bool:
    """Report whether the catalog-index-sanity workflow exists on a branch."""
    code, _ = gh(
        ["api", f"repos/{SANITY_REPO}/contents/.github/workflows/{SANITY_WORKFLOW}?ref={branch}"]
    )
    return code == 0


def release_sanity(announcement: dict, digest_sets: dict) -> dict:
    """Read the newest `/sanity` result comment for this chart."""
    chart_version = (announcement.get("chart") or {}).get("version")
    trigger = None
    if chart_version and CHART_VERSION_RE.fullmatch(chart_version):
        trigger = shlex.join(
            [
                "gh",
                "issue",
                "comment",
                SANITY_ISSUE,
                "-R",
                SANITY_REPO,
                "--body",
                f"/sanity {chart_version}",
            ]
        )
    if stream_below_harness(announcement):
        return {
            "available": False,
            "status": "unavailable",
            "reason": "the release plugin sanity harness is not available for this stream",
            "trigger": None,
        }
    comments = gh_json(["api", f"repos/{SANITY_REPO}/issues/{SANITY_ISSUE}/comments?per_page=100"])
    if comments is None or not isinstance(comments, list):
        return {
            "available": True,
            "status": "unknown",
            "reason": "gh could not read the release sanity issue",
            "trigger": trigger,
        }
    parsed = parse_release_sanity_comments([item for item in comments if isinstance(item, dict)])
    return {
        "available": True,
        "trigger": trigger,
        "results": parsed[:5],
        **release_sanity_result(parsed, chart_version, digest_sets),
    }


def catalog_index_sanity(announcement: dict, digest_sets: dict) -> dict:
    """Find the newest catalog-index-sanity run that proved the announced index."""
    branch = announcement["branch"]
    index = announcement.get("components", {}).get("catalog-index") or {}
    trigger = None
    if index.get("digest") and index.get("registry") and index.get("repository"):
        trigger = shlex.join(
            [
                "gh",
                "workflow",
                "run",
                SANITY_WORKFLOW,
                "-R",
                SANITY_REPO,
                "--ref",
                branch,
                "-f",
                f"catalog_index_image={index['registry']}/{index['repository']}@{index['digest']}",
            ]
        )
    if stream_below_harness(announcement) or not workflow_available(branch):
        return {
            "available": False,
            "status": "unavailable",
            "reason": f"{SANITY_WORKFLOW} is not on {branch}",
            "trigger": None,
        }
    runs = gh_json(
        [
            "run",
            "list",
            "-R",
            SANITY_REPO,
            "--workflow",
            SANITY_WORKFLOW,
            "--branch",
            branch,
            "--limit",
            "10",
            "--json",
            "databaseId,event,headBranch,conclusion,createdAt,url",
        ]
    )
    if runs is None or not isinstance(runs, list):
        return {
            "available": True,
            "status": "unknown",
            "reason": "gh could not list workflow runs",
            "trigger": trigger,
        }
    evidence = []
    for run in runs:
        if not isinstance(run, dict) or run.get("databaseId") is None:
            continue
        code, log = gh(
            ["run", "view", str(run["databaseId"]), "-R", SANITY_REPO, "--log"], timeout=180
        )
        if code != 0:
            continue
        parsed = parse_catalog_index_sanity_log(log)
        evidence.append({**run, **parsed})
        if parsed.get("digest") and parsed["digest"] in set(digest_sets.get("catalog-index") or []):
            break
    result = catalog_index_sanity_result(evidence, digest_sets)
    if result["status"] == "not-run":
        result["reason"] = f"no {SANITY_WORKFLOW} run on {branch} in the newest 10"
    elif result["status"] == "image-only":
        result["reason"] = "a run used the index, but its digest was not in the log"
    return {
        "available": True,
        "trigger": trigger,
        "runs": evidence,
        **result,
    }


def sanity(announcement: dict, quay: Quay) -> dict:
    """Run both GitHub sanity checks."""
    if not gh_available():
        unknown = {
            "available": None,
            "status": "unknown",
            "reason": "the gh CLI is not installed",
            "trigger": None,
        }
        return {
            "release_plugin_sanity": unknown,
            "catalog_index_sanity": dict(unknown),
        }
    # A stream below the harness has neither check, so it never needs digests.
    digest_sets = (
        {} if stream_below_harness(announcement) else announced_digest_sets(announcement, quay)
    )
    return {
        "release_plugin_sanity": release_sanity(announcement, digest_sets),
        "catalog_index_sanity": catalog_index_sanity(announcement, digest_sets),
    }


# --- Rendering ---


def _evidence_text(run: dict) -> str:
    """Render one run's per-component evidence for a table cell."""
    if not run.get("components"):
        overrides = run.get("overrides") or {}
        if overrides:
            return "overrides only"
        return "no evidence"
    parts = []
    for component in ("hub", "catalog-index", "chart", "operator"):
        entry = run["components"].get(component)
        if not entry:
            continue
        observation = next(
            (item for item in entry["evidence"] if item["state"] == entry["state"]),
            entry["evidence"][0],
        )
        value = observation["value"]
        if observation["kind"] == "digest":
            value = value.split(":", 1)[1][:8]
        if observation.get("resolved_from") == "tag-history":
            value = f"{observation['tag']}@tag-history" if observation.get("tag") else value
        parts.append(f"{component}={entry['state']}({value})")
    if run.get("operator_csv"):
        parts.append(f"csv={run['operator_csv']}")
    return " ".join(parts)


def render_scan_table(scan_report: dict) -> str:
    """Render the coverage table."""
    lines = [
        "| Status | Job | Run result | Evidence | Link |",
        "|:--|:--|:--|:--|:--|",
    ]
    for entry in scan_report["jobs"]:
        best = entry.get("best_run")
        icon, label = STATUS.get(entry["verdict"], ("?", entry["verdict"]))
        status = f"{icon} {label}"
        if best is None:
            detail = entry.get("error") or f"no run since {scan_report['since']}"
            lines.append(f"| {status} | {entry['repo_key']}/{entry['name']} | — | {detail} | — |")
            continue
        running = entry.get("running")
        note = f" · ⏳ in flight {running['url']}" if running else ""
        lines.append(
            f"| {status} | {entry['repo_key']}/{entry['name']} | {best['result']} | "
            f"{_evidence_text(best)}{note} | {best['url']} |"
        )
    return "\n".join(lines)


def render_plan_table(report: dict) -> str:
    """Render the required-job gap table."""
    lines = [
        "| Status | Requirement | Run | Trigger |",
        "|:--|:--|:--|:--|",
    ]
    icons = {"ok": "✅", "partial-only": "◐", "missing": "⛔"}
    for row in report["required"]:
        run = row["run"]
        run_text = f"{run['verdict']} ({run['result']}) {run['url']}" if run else row["reason"]
        trigger = row["trigger"]["command"] if row["status"] != "ok" else "—"
        note = " ⚠ shared cluster" if row["trigger"]["shared_cluster"] else ""
        if row["trigger"].get("warnings"):
            note += " ⚠ " + "; ".join(row["trigger"]["warnings"])
        lines.append(
            f"| {icons.get(row['status'], '?')} {row['status']} | {row['name']} | "
            f"{run_text} | `{trigger}`{note} |"
        )
    for problem in report.get("problems") or []:
        lines.append(f"\n> {problem}")
    return "\n".join(lines)


# --- CLI ---


def _load_json(path: str) -> dict:
    if path == "-":
        return json.load(sys.stdin)
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except OSError as error:
        raise RcVerifyError(f"Cannot read {path}: {error}") from error
    except json.JSONDecodeError as error:
        raise RcVerifyError(f"{path} is not JSON: {error}") from error


def _read_text(path: str | None) -> str:
    if path is None or path == "-":
        return sys.stdin.read()
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError as error:
        raise RcVerifyError(f"Cannot read {path}: {error}") from error


def _since(value: str | None) -> datetime.datetime:
    if not value:
        return datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
            days=DEFAULT_SINCE_DAYS
        )
    try:
        return _parse_time(value)
    except RcVerifyError as error:
        raise RcVerifyError(
            f"--since needs an ISO 8601 datetime such as 2026-12-16T00:00:00Z: {error}"
        ) from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rc_verify.py",
        description=(
            "Verify an RHDH release candidate: resolve the announced digests, classify "
            "the nightly runs that used them, and list the required jobs still missing."
        ),
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Examples:
  rc_verify.py parse --file announcement.txt > /tmp/rc.json
  rc_verify.py preflight --announcement /tmp/rc.json
  rc_verify.py scan --announcement /tmp/rc.json --since 2026-12-16T00:00:00Z --format table
  rc_verify.py plan --announcement /tmp/rc.json --scan /tmp/scan.json
  rc_verify.py sanity --announcement /tmp/rc.json

Every subcommand is read-only. Triggering a job, commenting on the sanity issue,
and dispatching a workflow are separate writes that go through /mutation-gate.
""",
    )
    subcommands = parser.add_subparsers(dest="command", required=True)

    parse_command = subcommands.add_parser("parse", help="Parse an RC announcement into JSON.")
    parse_command.add_argument(
        "--file", help="Announcement text file. Reads stdin when omitted or '-'."
    )

    preflight_command = subcommands.add_parser(
        "preflight", help="Resolve the announced digests and read the RC chart."
    )
    preflight_command.add_argument("--announcement", required=True, help="JSON from `parse`.")
    preflight_command.add_argument(
        "--timeout", type=int, default=DEFAULT_TIMEOUT, help="Per-request timeout."
    )

    scan_command = subcommands.add_parser(
        "scan", help="Classify the nightly runs on the release branch."
    )
    scan_command.add_argument("--announcement", required=True, help="JSON from `parse`.")
    scan_command.add_argument(
        "--since", help="Only runs started at or after this ISO 8601 time (default: 4 days ago)."
    )
    scan_command.add_argument(
        "--repo",
        choices=("rhdh", "overlays", "both"),
        default="both",
        help="Which repository's nightlies to scan (default: both).",
    )
    scan_command.add_argument(
        "--max-runs", type=int, default=DEFAULT_MAX_RUNS, help="Runs to read per job."
    )
    scan_command.add_argument(
        "--format", choices=("json", "table"), default="json", help="Output format."
    )
    scan_command.add_argument(
        "--timeout", type=int, default=DEFAULT_TIMEOUT, help="Per-request timeout."
    )

    plan_command = subcommands.add_parser(
        "plan", help="Compare the required jobs with the scan and print trigger inputs."
    )
    plan_command.add_argument("--announcement", required=True, help="JSON from `parse`.")
    plan_command.add_argument("--scan", required=True, help="JSON from `scan`.")
    plan_command.add_argument(
        "--format", choices=("json", "table"), default="json", help="Output format."
    )

    sanity_command = subcommands.add_parser(
        "sanity", help="Read the GitHub sanity checks for this candidate."
    )
    sanity_command.add_argument("--announcement", required=True, help="JSON from `parse`.")
    sanity_command.add_argument(
        "--timeout", type=int, default=DEFAULT_TIMEOUT, help="Per-request timeout."
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "parse":
            print(json.dumps(parse_announcement(_read_text(args.file)), indent=2))
            return 0

        announcement = _load_json(args.announcement)
        if args.command == "preflight":
            print(json.dumps(preflight(announcement, Quay(args.timeout)), indent=2))
            return 0
        if args.command == "scan":
            since = _since(args.since)
            repo_keys = ("rhdh", "overlays") if args.repo == "both" else (args.repo,)
            report = scan(
                announcement,
                since=since,
                repo_keys=repo_keys,
                max_runs=max(1, args.max_runs),
                prow=Prow(args.timeout),
                quay=Quay(args.timeout),
            )
            if args.format == "table":
                print(render_scan_table(report))
            else:
                print(json.dumps(report, indent=2))
            return 0
        if args.command == "plan":
            report = plan(announcement, _load_json(args.scan))
            if args.format == "table":
                print(render_plan_table(report))
            else:
                print(json.dumps(report, indent=2))
            return 0
        if args.command == "sanity":
            print(json.dumps(sanity(announcement, Quay(args.timeout)), indent=2))
            return 0
    except RcVerifyError as error:
        print(f"[ERROR] {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
