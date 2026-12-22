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

  parse       Slack announcement text (--file) or normalized JSON (--normalized) -> JSON
  preflight   resolve every announced Quay tag and digest, read the RC chart
  scan        classify recent nightly runs per job on the release branch
  plan        required-job gaps for the stream, with /rhdh-prow-trigger inputs
  triage      read every failed run: stage, failing tests, streak, and the JQL
  smoke-inputs  values the manual Helm and Operator smoke test needs
  sanity      release plugin sanity and catalog index sanity runs on GitHub

Typical session:

  rc_verify.py parse --file announcement.txt > /tmp/rc.json
  rc_verify.py preflight --announcement /tmp/rc.json
  rc_verify.py scan --announcement /tmp/rc.json
  rc_verify.py plan --announcement /tmp/rc.json --scan /tmp/scan.json \
      --preflight /tmp/preflight.json
  rc_verify.py triage --announcement /tmp/rc.json --scan /tmp/scan.json \
      --plan /tmp/plan.json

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
import xml.etree.ElementTree as ET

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
# A run that started shortly before a push can still pull the new build.
WINDOW_MARGIN = datetime.timedelta(hours=6)
DEFAULT_MAX_RUNS = 6
DEFAULT_TIMEOUT = 30
SCAN_WORKERS = 8
# A build log can be tens of megabytes. Keep the head and the tail: the setup
# lines that name the images sit at the start, the chart pulls and failures at
# the end, and nothing in between changes a verdict.
MAX_RESPONSE_BYTES = 64 * 1024 * 1024
# `parse` exits with its own code when the announcement it read is missing a
# required part, so a caller can tell a drifted message from a failed command.
EXIT_ERROR = 2
EXIT_INCOMPLETE = 3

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
VERSION = re.compile(r"(?<![\w.])(\d+)\.(\d+)\.(\d+)(?![\d.])")
RC_NUMBER = re.compile(r"(?:\bRC\s*|\brelease candidate\s*)(\d+)(?!\.\d)", re.IGNORECASE)
# The headline is the line that names the candidate. The hints are tried in
# order so a link in a later line cannot pass itself off as the headline.
HEADLINE_HINTS = (
    re.compile(r"available|ready for testing|release candidate|\brc", re.IGNORECASE),
    re.compile(r"\brhdh\b", re.IGNORECASE),
)
# One tolerant token for an announced image. The tag and the digest may be in
# the reference (`repo:tag@sha256:...`), in the parenthesized value that follows
# it, or later on the same line (a markdown table row). A URL path is skipped:
# only the start of a reference may follow a non-path character.
ANNOUNCEMENT_REF = re.compile(
    r"(?<![/\w.-])"
    r"(?P<ref>(?:(?:[a-z0-9-]+\.)+[a-z0-9-]+|localhost)(?::\d+)?/[A-Za-z0-9._/-]+)"
    r"(?::(?P<tag>[A-Za-z0-9][A-Za-z0-9._-]*))?"
    r"(?:@(?P<digest>sha256:[0-9a-f]{64}))?"
)
PARENTHESIZED = re.compile(r"^\s*\(\s*(?P<value>[^()\s]{1,80})\s*\)")
SAFE_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
CHART_INSTALL = re.compile(r"install\.sh\s+(?P<build>\d+\.\d+-\d+)(?P<ci>-CI)?")
CHART_NAMESPACE = re.compile(r"--namespace\s+(?P<namespace>[A-Za-z0-9._-]+)")
# 1.9 shipped no catalog index; from 1.10 on it is part of every announcement.
CATALOG_INDEX_MIN_STREAM = (1, 10)
# Component names a normalized announcement may carry. The chart is a top-level
# object of its own.
NORMALIZED_COMPONENTS = {name for name in COMPONENT_BY_REPOSITORY.values() if name != "chart"}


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
    # 1.10.7 announced `quay.io/rhdh/rag-content-rhel9`, without the `rhdh-`.
    if "rag-content" in repository:
        return "rag-content"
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
    """Return the announcement headline, which is the line that names the version.

    The bot often prints the headline and the start of the image list on one
    line (`... ready for testing ... *Quay Images:*```quay.io/...`), so the
    headline ends at the first code fence or image reference.
    """
    candidates = text.splitlines()
    for hints in HEADLINE_HINTS:
        for line in candidates:
            if hints.search(line) and VERSION.search(line):
                line = line.split("```", 1)[0]
                reference = ANNOUNCEMENT_REF.search(line)
                return line[: reference.start()] if reference else line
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


def _following_line(text: str, offset: int) -> str:
    """Return the next non-empty line after *offset*, stripped."""
    for line in text[offset:].splitlines():
        if line.strip():
            return line.strip()
    return ""


def _announcement_images(text: str) -> list[dict]:
    """Collect the announced images, tolerating every format the bot has used.

    The reference itself may carry one field (`repo:tag` or `repo@sha256:...`),
    both (`repo:tag@sha256:...`), or none. What it does not carry is looked for
    in the parenthesized value that follows it, later on the same line (a
    markdown table row), or on the next line (a digest printed underneath).
    """
    matches = list(ANNOUNCEMENT_REF.finditer(text))
    images: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for index, match in enumerate(matches):
        line_end = text.find("\n", match.end())
        if line_end < 0:
            line_end = len(text)
        tail_end = line_end
        if index + 1 < len(matches) and matches[index + 1].start() < line_end:
            tail_end = matches[index + 1].start()
        tail = text[match.end() : tail_end]

        tag = match.group("tag")
        digest = match.group("digest")
        parenthesized = PARENTHESIZED.match(tail)
        value = parenthesized.group("value") if parenthesized else ""
        if value.startswith("sha256:"):
            digest = digest or value
        elif SAFE_TAG.fullmatch(value):
            tag = tag or value

        if digest is None:
            found = INDEX_DIGEST_RE.search(tail)
            if found is None:
                following = _following_line(text, line_end)
                if following and not ANNOUNCEMENT_REF.search(following):
                    found = INDEX_DIGEST_RE.search(following)
            digest = found.group(0) if found else None
        if tag is None:
            found = TAG_RE.search(tail)
            tag = found.group(0) if found else None
        if tag is None and digest is None:
            continue

        image = announcement_image(match.group("ref"), digest, tag or "")
        key = (image["ref"], image["tag"])
        if key in seen:
            continue
        seen.add(key)
        images.append(image)
    return images


def _missing_parts(components: dict, chart: dict | None, stream: str) -> list[str]:
    """Name every part a verification needs that the announcement did not carry."""
    required = ["hub"]
    major, minor = (int(part) for part in stream.split("."))
    if (major, minor) >= CATALOG_INDEX_MIN_STREAM:
        required.append("catalog-index")
    missing: list[str] = []
    for name in required:
        image = components.get(name)
        if not image:
            missing.append(f"{name}: the announcement lists no image")
            continue
        if not image.get("digest"):
            missing.append(f"{name}: the announcement carries no digest")
        if not image.get("tag"):
            missing.append(f"{name}: the announcement carries no build tag")
    if not chart or not chart.get("build"):
        missing.append("chart: the announcement carries no chart build")
    return missing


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

    images = _announcement_images(cleaned)

    components = {
        image["component"]: dict(image)
        for image in images
        if image["component"] != "other" and image["component"] != "chart"
    }

    warnings: list[str] = []
    chart: dict | None = None
    chart_image = next((image for image in images if image["component"] == "chart"), None)
    install = CHART_INSTALL.search(cleaned)
    if chart_image is not None or install is not None:
        chart_build = chart_image["tag"].strip() if chart_image is not None else ""
        digest = chart_image["digest"] if chart_image is not None else None
        if chart_build:
            build = chart_build[:-3] if chart_build.endswith("-CI") else chart_build
        elif install is not None:
            build = install.group("build")
        else:
            build = ""
        namespace = CHART_NAMESPACE.search(cleaned)
        chart = {
            "build": build,
            "version": f"{build}-CI" if build else None,
            "tag": build or None,
            "digest": digest,
            "namespace": namespace.group("namespace") if namespace else None,
        }
        install_build = ""
        if install is not None:
            install_build = f"{install.group('build')}{install.group('ci') or ''}"
        if chart_build and install_build and install.group("build") != build:
            # Keep the chart image: it is the one the release owner pinned by
            # digest. Record and report the disagreement instead of choosing.
            chart["install_build"] = install_build
            warnings.append(
                f"chart: the chart image is build {build} but install.sh uses "
                f"{install_build}; keeping the chart image build"
            )

    missing = _missing_parts(components, chart, stream)
    return {
        "version": f"{major}.{minor}.{patch}",
        "stream": stream,
        "kind": "y-stream" if patch == 0 else "z-stream",
        "rc": int(rc_match.group(1)) if rc_match else None,
        "branch": f"release-{stream}",
        "source": "text",
        "header": header.strip(),
        "chart": chart,
        "components": components,
        "images": images,
        "rhec_images": [image for image in images if image["registry"] != "quay.io"],
        "complete": not missing,
        "missing": missing,
        "warnings": warnings,
    }


def _normalized_component(name: str, entry: object, problems: list[str]) -> dict | None:
    """Validate one normalized component entry and describe it as an image."""
    label = f"components.{name}"
    if name not in NORMALIZED_COMPONENTS:
        expected = ", ".join(sorted(NORMALIZED_COMPONENTS))
        problems.append(f"{label}: unknown component; expected one of {expected}")
        return None
    if not isinstance(entry, dict):
        problems.append(f"{label}: expected an object with ref or repository, digest, and tag")
        return None
    raw_ref = entry.get("ref") or entry.get("repository")
    if not isinstance(raw_ref, str) or not raw_ref.strip():
        problems.append(f"{label}: needs a ref or repository")
        return None
    raw_ref = raw_ref.strip()
    parsed = ANNOUNCEMENT_REF.fullmatch(raw_ref)
    if parsed is not None:
        registry, repository = _split_ref(parsed.group("ref"))
        ref_tag, ref_digest = parsed.group("tag"), parsed.group("digest")
    else:
        registry, repository = "quay.io", raw_ref.strip("/")
        ref_tag = ref_digest = None
    if registry != "quay.io" or not repository.startswith("rhdh/"):
        problems.append(f"{label}: ref {raw_ref!r} is not under quay.io/rhdh/")
        return None
    actual = component_for(repository)
    if actual != name:
        problems.append(f"{label}: {repository} is the {actual} component, not {name}")
        return None

    tag = entry.get("tag")
    if tag is None:
        tag = ref_tag
    if tag is not None and (not isinstance(tag, str) or TAG_RE.fullmatch(tag.strip()) is None):
        problems.append(f"{label}.tag: expected a build tag such as 2.1-169 (got {tag!r})")
        tag = None
    digest = entry.get("digest")
    if digest is None:
        digest = ref_digest
    if digest is not None and (
        not isinstance(digest, str) or INDEX_DIGEST_RE.fullmatch(digest.strip()) is None
    ):
        problems.append(f"{label}.digest: expected sha256:<64 hex> (got {digest!r})")
        digest = None
    return announcement_image(f"{registry}/{repository}", digest, tag.strip() if tag else "")


def parse_normalized(data: dict) -> dict:
    """Validate an agent-written announcement and derive the text parse's fields.

    This is the fallback for a message whose format drifted past what
    `parse_announcement` can read. The input is the smallest set of facts the
    message states; every shape is checked and every problem is reported at
    once, so a typo cannot quietly become an empty or partial verification.
    """
    problems: list[str] = []
    if not isinstance(data, dict):
        raise RcVerifyError("Normalized announcement: expected a JSON object")

    version = data.get("version")
    match = VERSION.fullmatch(version.strip()) if isinstance(version, str) else None
    if match is None:
        problems.append(f"version: expected X.Y.Z such as 2.1.1 (got {version!r})")
        major = minor = patch = 0
    else:
        major, minor, patch = (int(part) for part in match.groups())

    rc = data.get("rc")
    if rc is not None and (not isinstance(rc, int) or isinstance(rc, bool) or rc < 0):
        problems.append(f"rc: expected an integer or null (got {rc!r})")

    components: dict[str, dict] = {}
    raw_components = data.get("components")
    if not isinstance(raw_components, dict) or not raw_components:
        problems.append("components: expected an object with at least the hub image")
    else:
        for name, entry in raw_components.items():
            image = _normalized_component(name, entry, problems)
            if image is not None:
                components[name] = image

    chart: dict | None = None
    raw_chart = data.get("chart")
    if raw_chart is not None:
        if not isinstance(raw_chart, dict):
            problems.append("chart: expected an object with build, digest, and namespace")
        else:
            build = raw_chart.get("build")
            if not isinstance(build, str) or CHART_VERSION_RE.fullmatch(build.strip()) is None:
                problems.append(
                    f"chart.build: expected a chart build such as 2.1-258 (got {build!r})"
                )
            else:
                build = build.strip()
                build = build[:-3] if build.endswith("-CI") else build
                digest = raw_chart.get("digest")
                if digest is not None and (
                    not isinstance(digest, str) or INDEX_DIGEST_RE.fullmatch(digest.strip()) is None
                ):
                    problems.append(f"chart.digest: expected sha256:<64 hex> (got {digest!r})")
                    digest = None
                namespace = raw_chart.get("namespace")
                if namespace is not None and (
                    not isinstance(namespace, str)
                    or re.fullmatch(r"[A-Za-z0-9._-]+", namespace.strip()) is None
                ):
                    problems.append(
                        f"chart.namespace: expected a namespace such as rhdh-2-1-1-rc1 "
                        f"(got {namespace!r})"
                    )
                    namespace = None
                chart = {
                    "build": build,
                    "version": f"{build}-CI",
                    "tag": build,
                    "digest": digest,
                    "namespace": namespace.strip() if isinstance(namespace, str) else None,
                }

    if problems:
        raise RcVerifyError(
            "Normalized announcement is invalid:\n"
            + "\n".join(f"  - {problem}" for problem in problems)
        )

    stream = f"{major}.{minor}"
    images = list(components.values())
    if chart is not None:
        images.append(announcement_image("quay.io/rhdh/chart", chart["digest"], chart["build"]))
    missing = _missing_parts(components, chart, stream)
    return {
        "version": f"{major}.{minor}.{patch}",
        "stream": stream,
        "kind": "y-stream" if patch == 0 else "z-stream",
        "rc": rc,
        "branch": f"release-{stream}",
        "source": "normalized",
        "header": None,
        "chart": chart,
        "components": components,
        "images": images,
        "rhec_images": [],
        "complete": not missing,
        "missing": missing,
        "warnings": [],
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


def rc_component_count(run: dict) -> int:
    """Count the components a run proved to be the announced build."""
    return sum(1 for entry in (run.get("components") or {}).values() if entry.get("state") == "rc")


def used_rc(run: dict) -> bool:
    """Report whether a run *used* the RC, as opposed to only proving other builds.

    A `partial` run on newer builds says nothing about when the RC reached the
    job, so one proven RC component is the bar.
    """
    return run.get("verdict") == "rc" or rc_component_count(run) > 0


def best_run(runs: list[dict]) -> dict | None:
    """Pick the run that proves the most about this candidate.

    Within one verdict, the run that proved more RC components wins, then a
    passing run, then the newest: a `partial` run with the RC hub and index says
    more about the candidate than a later `partial` run on newer builds.
    """
    if not runs:
        return None
    return max(
        runs,
        key=lambda run: (
            VERDICT_RANK[run["verdict"]],
            rc_component_count(run),
            (run.get("result") or "").upper() == "SUCCESS",
            run["started"],
        ),
    )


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
# Without a preflight report a trigger cannot be checked against the tags as they
# resolve right now: an RC tag can be re-pushed hours after the announcement.
UNCHECKED_WARNING = (
    "preflight was not supplied: re-run it right before triggering, or the run may "
    "test a build the tag was moved to after the announcement"
)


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


def trigger_inputs(
    announcement: dict, requirement: dict, short: str, preflight: dict | None = None
) -> dict:
    """Return the /rhdh-prow-trigger flags that pin this candidate.

    The catalog index is pinned by its announced digest (`repo@sha256:...`), so
    a tag re-pushed after the announcement cannot send the run at another
    build: rhdh CI splits the value on its last `:` and the chart renders
    `repository@sha256` plus the hex back into the same reference, the
    Operator path injects the string as-is, and the overlay harness rebuilds
    the same reference through the chart. The hub and the chart still go by
    tag. Operator jobs cannot be pinned to the RC operator build: they install
    the newest `-v X.Y` IIB. Say so instead of printing a flag that does
    nothing. Every value is checked against the shape a real build has before it
    reaches a command, and quoted after that: the announcement is pasted text,
    and a typo must not become shell input.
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
    if index.get("registry") and index.get("repository"):
        if index.get("digest") and INDEX_DIGEST_RE.fullmatch(index["digest"]):
            index_ref = f"{index['registry']}/{index['repository']}@{index['digest']}"
        elif index.get("digest"):
            warnings.append(f"catalog index digest {index['digest']!r} is not a digest")
        elif index.get("tag") and TAG_RE.fullmatch(index["tag"]):
            index_ref = f"{index['registry']}/{index['repository']}:{index['tag']}"
        elif index.get("tag"):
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

    check = trigger_check(announcement, requirement, short, preflight)
    if check["unchecked"]:
        warnings.append(UNCHECKED_WARNING)

    return {
        "job": job,
        "args": args,
        "command": shlex.join(["/rhdh-prow-trigger", *args]),
        "blocked": check["blocked"],
        "blocked_reason": check["blocked_reason"],
        "warnings": warnings,
        "shared_cluster": is_shared_cluster(short),
        "note": (
            "Operator jobs install the newest -v X.Y IIB; only the hub image and the "
            "catalog index are pinned."
            if "operator" in short
            else None
        ),
    }


def trigger_pins(announcement: dict, requirement: dict, short: str) -> list[dict]:
    """Return the announced builds a trigger's overrides actually pin.

    A rhdh Helm job pins the hub tag, the catalog index, and the chart version; a
    rhdh Operator job pins the hub and the index but not the chart; an overlay
    job takes only the index. The index is pinned by digest when the
    announcement carries one, so only the digest's existence matters for it.
    """
    components = announcement.get("components") or {}
    pins: list[dict] = []
    if requirement["repo"] == RHDH_REPO:
        hub = components.get("hub") or {}
        if hub.get("tag"):
            pins.append({"component": "hub", "flag": "--tag", "tag": hub["tag"]})
    index = components.get("catalog-index") or {}
    if index.get("digest") and INDEX_DIGEST_RE.fullmatch(index["digest"]):
        pins.append(
            {
                "component": "catalog-index",
                "flag": "--catalog-index-image",
                "tag": index.get("tag"),
                "digest": index["digest"],
            }
        )
    elif index.get("tag"):
        pins.append(
            {"component": "catalog-index", "flag": "--catalog-index-image", "tag": index["tag"]}
        )
    chart = announcement.get("chart") or {}
    if requirement["repo"] == RHDH_REPO and "operator" not in short and chart.get("version"):
        pins.append({"component": "chart", "flag": "--chart-version", "tag": chart["version"]})
    return pins


def trigger_check(
    announcement: dict, requirement: dict, short: str, preflight_report: dict | None
) -> dict:
    """Decide whether a trigger would still test the announced build.

    Every tag the trigger pins is looked up in the preflight report. Anything but
    `match` blocks the command: an RC tag that was re-pushed after the
    announcement sends the run at a different build. A catalog index pinned by
    digest blocks only when the announced digest cannot be shown to exist. The
    chart is the other exception,
    and the preflight report says whether it applies: the announced chart digest
    is the pipeline's build image, not the Helm chart, so an `X.Y-N-CI` tag that
    was never re-pointed and carries the announced version is the same build.
    """
    if preflight_report is None:
        return {"blocked": False, "blocked_reason": None, "unchecked": True}
    for pin in trigger_pins(announcement, requirement, short):
        if pin["component"] == "chart":
            entry = preflight_report.get("chart") or {}
            recorded = entry.get("version")
        else:
            entry = (preflight_report.get("components") or {}).get(pin["component"]) or {}
            recorded = entry.get("tag")
        state = entry.get("state")
        label = pin.get("digest") or pin["tag"]
        if pin.get("digest"):
            recorded = entry.get("announced_digest")
        if recorded is not None and recorded != label:
            # A preflight from another candidate says nothing about this pin.
            return {
                "blocked": True,
                "blocked_reason": (
                    f"{pin['flag']} {label} is not what preflight checked "
                    f"({recorded}); re-run preflight against this announcement"
                ),
                "unchecked": False,
            }
        if pin["component"] == "chart" and entry.get("same_build") in {
            "child",
            "unmoved-build-tag",
        }:
            continue
        if state == "match":
            continue
        if pin.get("digest") and (
            state == "tag-moved" or (state == "missing" and entry.get("announced_exists"))
        ):
            # Pinned by digest: the tag is not used, and the announced digest
            # still exists.
            continue
        if state in (None, "unknown"):
            reason = (
                f"{pin['flag']} {label} could not be verified by preflight; "
                "re-run preflight before triggering this job"
            )
            return {"blocked": True, "blocked_reason": reason, "unchecked": False}
        if pin.get("digest"):
            reason = (
                f"{pin['flag']} {label}: preflight reports {state} for {pin['component']}, so "
                "the announced digest cannot be shown to exist; a run could not pull it"
            )
            return {"blocked": True, "blocked_reason": reason, "unchecked": False}
        resolved = entry.get("resolved_digest") or "nothing"
        announced = entry.get("announced_digest") or "digest"
        reason = (
            f"{pin['flag']} {pin['tag']} resolves to {resolved} ({state}), not the "
            f"announced {announced}; a run would test a different build"
        )
        if pin["component"] == "chart" and entry.get("same_build_note"):
            reason += f" ({entry['same_build_note']})"
        return {"blocked": True, "blocked_reason": reason, "unchecked": False}
    return {"blocked": False, "blocked_reason": None, "unchecked": False}


def job_status(entry: dict) -> str:
    """Reduce one scanned job to the plan's ok / partial-only / missing vocabulary."""
    best = entry.get("best_run")
    if best is None or best.get("result") != "SUCCESS":
        return "missing"
    if best.get("verdict") == "rc":
        return "ok"
    return "partial-only" if best.get("verdict") == "partial" else "missing"


def plan(announcement: dict, scan: dict, preflight: dict | None = None) -> dict:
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
                rc_component_count(pair[1]),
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
            unproven = [
                f"{name}={entry.get('state')}"
                for name, entry in sorted((chosen[1].get("components") or {}).items())
                if entry.get("state") != "rc"
            ]
            missing = [
                name
                for name in required_components(requirement["repo_key"], chosen[0]["name"])
                if name not in (chosen[1].get("components") or {})
            ]
            unproven += [f"{name}=no evidence" for name in missing]
            detail = f" ({', '.join(unproven)})" if unproven else ""
            reason = f"only a partial RC run passed{detail}; confirm or re-run"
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
                "trigger": trigger_inputs(announcement, requirement, target, preflight),
            }
        )

    # Every configured job is listed, not only the required ones: the plan is the
    # coverage picture, and `relevant` is what decides whether a job counts. A
    # group member is relevant through its group, and shows the group's status so
    # a red row does not contradict a covered group.
    covering: dict[tuple[str, str], dict] = {}
    for requirement, row in zip(requirements, rows):
        for member in requirement["members"]:
            covering[(REPOS[requirement["repo_key"]], member)] = row
    jobs: list[dict] = []
    for entry in scan.get("jobs", []):
        key = (entry.get("repo"), entry.get("name"))
        row = covering.get(key)
        best = entry.get("best_run") or {}
        jobs.append(
            {
                "repo": key[0],
                "name": key[1],
                "relevant": row is not None,
                "group": row["name"] if row and row["group"] else None,
                "status": row["status"] if row else job_status(entry),
                "verdict": entry.get("verdict"),
                "result": best.get("result"),
                "url": best.get("url"),
                "running": entry.get("running"),
            }
        )

    gaps = [row for row in rows if row["status"] != "ok"]
    # Every reason `ok` is false, in one place: a gap, a blocked trigger, or a
    # scan problem. An empty list next to `"ok": false` would explain nothing.
    repo_keys = {repo: key for key, repo in REPOS.items()}

    def label(row: dict) -> str:
        return f"{repo_keys.get(row['repo'], row['repo'])}/{row['name']}"

    open_items = [f"{label(row)}: {row['status']} — {row['reason']}" for row in gaps]
    open_items += [
        f"{label(row)}: trigger blocked — {row['trigger']['blocked_reason']}"
        for row in gaps
        if row["trigger"].get("blocked")
    ]
    open_items += problems
    if not rows:
        open_items.append("no required job was derived, so nothing can be called covered")
    return {
        "version": announcement["version"],
        "kind": announcement["kind"],
        "branch": announcement["branch"],
        "required": rows,
        "gaps": gaps,
        "jobs": jobs,
        "problems": problems,
        "open": open_items,
        # Fail closed: an empty plan is not a pass.
        "ok": bool(rows) and not problems and not gaps,
    }


# --- Smoke test inputs (pure) ---


def smoke_inputs(announcement: dict) -> dict:
    """Return the values /rhdh-smoke-tests needs for this candidate.

    The chart and the catalog index are built separately, so the index tag is the
    one its own announcement line names, never the chart's build number. The
    smoke installs the previous GA before the candidate; the first GA of a stream
    has none, so the target is installed fresh. Every value is checked against
    the shape a build has before it is printed.
    """
    version = announcement.get("version") or ""
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version)
    if match is None:
        raise RcVerifyError(f"the announcement carries no usable version ({version!r})")
    major, minor, patch = (int(part) for part in match.groups())
    chart = announcement.get("chart") or {}
    components = announcement.get("components") or {}
    index = components.get("catalog-index") or {}

    def checked(name: str, value: str | None, pattern: re.Pattern) -> str:
        if not value or not pattern.fullmatch(value):
            raise RcVerifyError(
                f"the announcement carries no usable {name} for the smoke test ({value!r})"
            )
        return value

    def optional_digest(component: str) -> str | None:
        digest = (components.get(component) or {}).get("digest")
        return None if digest is None else checked(f"{component} digest", digest, INDEX_DIGEST_RE)

    chart_build = checked("chart version", chart.get("version"), CHART_VERSION_RE)
    operator_digest = optional_digest("operator")
    bundle_digest = optional_digest("operator-bundle")
    if not index.get("registry") or not index.get("repository"):
        raise RcVerifyError("the announcement carries no usable catalog index repository")
    index_tag = (
        f"{index['registry']}/{index['repository']}:"
        f"{checked('catalog index tag', index.get('tag'), TAG_RE)}"
    )
    notes = [
        "INDEX_TAG may no longer resolve to this build: /rhdh-smoke-tests compares it "
        "with INDEX_DIGEST and tests the digest when the tag moved.",
        "NEXT_STREAM and NEXT_GA are left empty: /rhdh-smoke-tests resolves the next "
        "stream's latest GA itself, and only while it stays in the same major; "
        "1.y to 2.y is its opt-in cross-major chain (XMAJOR=1).",
    ]
    if patch == 0:
        notes.append(
            f"PREV_GA is empty because {version} is the first GA of its stream: "
            "install TARGET_VER fresh."
        )
    if operator_digest is None or bundle_digest is None:
        notes.append(
            "OPERATOR_DIGEST or BUNDLE_DIGEST is empty because the announcement lists no "
            "such image: the Operator target can be reported unproven, never passed."
        )
    return {
        "MODE": "rc",
        "STREAM": f"{major}.{minor}",
        "TARGET_VER": version,
        # Quay carries Helm charts as X.Y-N-CI, never as a bare X.Y-N tag.
        "TARGET_CHART": chart_build if chart_build.endswith("-CI") else f"{chart_build}-CI",
        "CHART_REF": "oci://quay.io/rhdh/chart",
        "INDEX_TAG": index_tag,
        "INDEX_DIGEST": checked("catalog index digest", index.get("digest"), INDEX_DIGEST_RE),
        # Tags and the IIB move; only these digests prove the RC build was installed.
        "HUB_DIGEST": checked(
            "hub digest", (components.get("hub") or {}).get("digest"), INDEX_DIGEST_RE
        ),
        "OPERATOR_DIGEST": operator_digest,
        "BUNDLE_DIGEST": bundle_digest,
        "PREV_GA": f"{major}.{minor}.{patch - 1}" if patch else None,
        "NEXT_STREAM": None,
        "NEXT_GA": None,
        "NOTES": notes,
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
        """Return every tag interval whose name contains *like*, with its digest.

        Expired intervals are included: a build tag that was re-pointed to a
        respin (`2.1-170` pushed twice) still names the build of the digest a
        run pulled before the respin.
        """
        key = (repository, like)
        with self._lock:
            if key in self._tags:
                return self._tags[key]
        query = urllib.parse.urlencode(
            {"limit": 100, "onlyActiveTags": "false", "filter_tag_name": f"like:{like}"}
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

    2.y nests it at `catalogIndex.image.{registry,repository,tag,digest}`. 1.y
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

# A Helm chart manifest carries this config media type; the OCI image index the
# chart pipeline announces wraps a build image with the plain OCI one instead.
HELM_CONFIG_MEDIA_TYPE = "application/vnd.cncf.helm.config.v1+json"
CHART_VERSION_ANNOTATION = "org.opencontainers.image.version"


def chart_build_proof(
    quay: Quay,
    repository: str,
    version: str,
    manifest: dict,
    announced_children: list[str],
) -> dict:
    """Show whether the chart tag installs the announced build.

    The announced chart digest is the OCI image index the chart pipeline built,
    not the Helm chart: Helm installs the `X.Y-N-CI` tag. The tag is the same
    build when it is one of the announced index's children, or when its Quay
    history shows it was never re-pointed and the manifest on it is a Helm chart
    carrying the announced version. Anything else is reported with a note, which
    the plan uses as the blocked reason.
    """
    resolved = manifest.get("digest")
    if resolved and resolved in set(announced_children):
        return {"same_build": "child", "same_build_note": None}
    if manifest.get("status") != 200:
        return {"same_build": None, "same_build_note": "the tag has no manifest to inspect"}
    try:
        history = quay.tag_history(repository, version)
    except RcVerifyError as error:
        return {
            "same_build": None,
            "same_build_note": f"the tag history could not be read ({error})",
        }
    if not history:
        return {"same_build": None, "same_build_note": "the tag has no readable history"}
    if len(history) > 1:
        return {"same_build": None, "same_build_note": "the tag was re-pointed"}
    body = manifest.get("body") or {}
    config = (body.get("config") or {}).get("mediaType")
    if config != HELM_CONFIG_MEDIA_TYPE:
        return {
            "same_build": None,
            "same_build_note": (
                f"the tag manifest is not a Helm chart ({config or 'no config media type'})"
            ),
        }
    recorded = (body.get("annotations") or {}).get(CHART_VERSION_ANNOTATION)
    if recorded != version:
        return {
            "same_build": None,
            "same_build_note": f"the tag manifest is chart version {recorded!r}, not {version}",
        }
    return {"same_build": "unmoved-build-tag", "same_build_note": None}


def absent_tag_state(image: dict, quay: Quay) -> tuple[str, bool]:
    """Tell a pruned build apart from a wrong announcement when the tag is gone.

    Quay garbage-collects old CI tags together with their history, so a tag that
    is absent, whose announced digest is absent too, and that Quay has no record
    of was deleted: the candidate cannot be verified any more. If the announced
    digest still exists, only the tag is wrong, which is `missing`. The second
    value says whether the announced digest still resolves, so a digest pin can
    still pull the build.
    """
    if not image.get("digest"):
        return "missing", False
    announced = quay.manifest(image["repository"], image["digest"])
    if announced["status"] == 200:
        return "missing", True
    history = quay.tag_history(image["repository"], image["tag"])
    if not history:
        return "pruned", False
    # A retained history that once carried the announced digest proves the build
    # was published, then removed.
    if any(entry.get("digest") == image["digest"] for entry in history):
        return "pruned", False
    return "missing", False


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
            tag = image.get("tag") or ""
            digest = image.get("digest")
            if not tag and not digest:
                entry["state"] = "unknown"
                problems.append(f"{component}: the announcement carries neither a tag nor a digest")
            else:
                # A digest-only announcement names no tag. Resolving the empty
                # string would 404 and be misread as a missing build, so resolve
                # the digest and report the absent tag instead.
                manifest = quay.manifest(image["repository"], tag or digest)
                entry["resolved_digest"] = manifest["digest"]
                entry["children"] = [child["digest"] for child in quay.children(manifest)]
                if not tag:
                    if manifest["status"] == 200:
                        entry["state"] = "match"
                        problems.append(
                            f"{component}: the announcement lists no tag; {digest} exists and "
                            "is the announced build"
                        )
                    else:
                        entry["state"] = "pruned"
                        problems.append(
                            f"{component}: the announced digest {digest} is gone and no tag "
                            "names the build; it was garbage-collected"
                        )
                elif manifest["status"] == 404:
                    entry["state"], entry["announced_exists"] = absent_tag_state(image, quay)
                    if entry["state"] == "pruned":
                        problems.append(
                            f"{component}: tag {image['tag']} and the announced digest "
                            f"{image['digest']} are both gone; the build was garbage-collected "
                            "and this RC cannot be verified any more"
                        )
                    elif entry["announced_exists"]:
                        problems.append(
                            f"{image['repository']}:{image['tag']} does not exist in Quay; "
                            f"the announced {digest} still exists"
                        )
                    else:
                        problems.append(
                            f"{image['repository']}:{image['tag']} does not exist in Quay"
                        )
                elif not digest:
                    entry["state"] = "unknown"
                    problems.append(f"{component}: the announcement carries no digest to compare")
                elif manifest["digest"] == digest:
                    entry["state"] = "match"
                else:
                    announced = quay.manifest(image["repository"], digest)
                    if announced["status"] == 200:
                        entry["state"] = "tag-moved"
                        entry["announced_children"] = [
                            child["digest"] for child in quay.children(announced)
                        ]
                        problems.append(
                            f"{component}: tag {image['tag']} now resolves to "
                            f"{manifest['digest']}, not the announced {digest} "
                            "(the announced digest still exists)"
                        )
                    else:
                        entry["state"] = "mismatch"
                        problems.append(
                            f"{component}: tag {image['tag']} resolves to {manifest['digest']} "
                            f"and the announced {digest} is not in the repository"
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
    notes: list[str] = []
    moved: str | None = None
    chart = announcement.get("chart") or {}
    chart_report: dict = {
        "version": chart.get("version"),
        "announced_digest": chart.get("digest"),
        "state": "unknown",
        "same_build": None,
        "same_build_note": None,
    }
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
                    chart_report["announced_children"] = [
                        child["digest"] for child in quay.children(announced)
                    ]
                    for child in quay.children(announced):
                        child_manifest = quay.manifest(repository, child["digest"])
                        if child_manifest["status"] == 200:
                            candidates.append(("announced-child", child_manifest))
                    moved = (
                        f"chart: tag {chart['version']} resolves to {by_tag['digest']}, not the "
                        f"announced {chart['digest']} (the announced digest still exists)"
                    )
                else:
                    chart_report["state"] = "mismatch"
                    problems.append(
                        f"chart: tag {chart['version']} resolves to {by_tag['digest']} and the "
                        f"announced {chart['digest']} is not in the repository"
                    )

            if chart_report["state"] in {"tag-moved", "mismatch"}:
                proof = chart_build_proof(
                    quay,
                    repository,
                    chart["version"],
                    by_tag,
                    chart_report.get("announced_children") or [],
                )
                chart_report.update(proof)
                if moved and proof["same_build"] is not None:
                    # The usual shape, not a finding: the announced digest is the
                    # pipeline's build image and the tag is the Helm chart it made.
                    notes.append(f"{moved}; same build proven by {proof['same_build']}")
                elif moved:
                    problems.append(moved)
                if proof["same_build"] is None:
                    problems.append(
                        f"chart: {chart['version']} cannot be shown to be the announced build: "
                        f"{proof['same_build_note']}"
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
        "not_checked": not_checked_images(announcement),
        "problems": problems,
        "notes": notes,
    }


def not_checked_images(announcement: dict) -> list[dict]:
    """List the announced images preflight does not resolve, and why.

    Only the anonymous quay.io registry is read. The Red Hat registries need a
    login, so their images are reported as unchecked rather than left out.
    """
    return [
        {
            "ref": image.get("ref"),
            "tag": image.get("tag"),
            "digest": image.get("digest"),
            "reason": f"{image.get('registry')} needs authentication; not resolved by preflight",
        }
        for image in announcement.get("rhec_images") or []
    ]


def _iso_timestamp(seconds: int) -> str:
    moment = datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc)
    return moment.isoformat().replace("+00:00", "Z")


def announced_push_times(announcement: dict, quay: Quay) -> dict[str, str]:
    """Return when each announced build first appeared under its build tag.

    Nightlies pick an RC up from the floating stream tag as soon as it is
    pushed, which is often a day before the announcement, so the push time is
    where the useful scan window opens. The chart's announced digest is the
    pipeline's build image, so its `-CI` tag's first interval is used instead.
    """
    pushed: dict[str, str] = {}
    components = announcement.get("components") or {}
    for component in ("hub", "catalog-index"):
        image = components.get(component) or {}
        if image.get("registry") != "quay.io" or not image.get("tag") or not image.get("digest"):
            continue
        try:
            history = quay.tag_history(image["repository"], image["tag"])
        except RcVerifyError as error:
            print(f"[WARN] {component}: tag history unreadable: {error}", file=sys.stderr)
            continue
        starts = [entry["start_ts"] for entry in history if entry["digest"] == image["digest"]]
        if starts:
            pushed[component] = _iso_timestamp(min(starts))
    chart = announcement.get("chart") or {}
    if chart.get("version"):
        try:
            history = quay.tag_history("rhdh/chart", chart["version"])
        except RcVerifyError as error:
            print(f"[WARN] chart: tag history unreadable: {error}", file=sys.stderr)
            history = []
        if history:
            pushed["chart"] = _iso_timestamp(min(entry["start_ts"] for entry in history))
    return pushed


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


def select_runs(runs: list[dict], max_runs: int) -> list[dict]:
    """Bound the runs read per job, keeping the ones that can prove the RC.

    *runs* is newest first. The RC reaches a job early in the window, so the
    oldest runs are kept; the newest one is kept too, because it says whether a
    run is still in flight and what the job does now.
    """
    if len(runs) <= max_runs:
        return runs
    if max_runs <= 1:
        return runs[:1]
    return [runs[0], *runs[-(max_runs - 1) :]]


def scan(
    announcement: dict,
    *,
    since: datetime.datetime | None,
    repo_keys: tuple[str, ...],
    max_runs: int,
    prow: Prow,
    quay: Quay,
) -> dict:
    """Classify the recent nightly runs of every configured job on the branch.

    Without *since*, the window opens a margin before the earliest Quay push of
    the announced builds, falling back to a fixed number of days back.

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
    pushed = announced_push_times(announcement, quay)
    since_source = "flag"
    if since is None:
        if pushed:
            since = min(_parse_time(value) for value in pushed.values()) - WINDOW_MARGIN
            since_source = "push-time"
        else:
            since = _since(None)
            since_source = "default"
            print(
                f"[WARN] no Quay push time was found for the announced builds; the window "
                f"falls back to {DEFAULT_SINCE_DAYS} days back and may miss the runs that "
                "used the RC",
                file=sys.stderr,
            )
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
            recent = select_runs(
                [run for run in history if run["started"] and _parse_time(run["started"]) >= since],
                max_runs,
            )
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
        "since_source": since_source,
        "pushed": pushed,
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


# --- Failure triage ---

TRIAGE_WORKERS = 4
DEFAULT_HISTORY = 10
# Recurrence only needs to know whether a test failed before, not how often it
# ever did, so a handful of earlier runs is enough and keeps the fetch small.
TRIAGE_RECURRENCE_RUNS = 5
JQL_MAX_TERMS = 16
# Long enough for a full ProwJob name, which tickets paste through the Prow URL.
JQL_MAX_TERM_CHARS = 120
JQL_MAX_TESTS = 5
# A streak this long is the job's own problem, whatever killed the latest run.
STREAK_ACKNOWLEDGE_MIN = 3
# A result Prow writes for a run that ended: anything else is still in flight.
FAILED_RESULTS = {"FAILURE", "ERROR", "ABORTED"}
TIMEOUT_TESTCASE = "Job run should complete before timeout"
# A step named after one of these never tests the candidate: it provisions the
# cluster, tears it down, or reports the result. Its failure says the job never
# got as far as the build.
PROVISIONING_STEP = re.compile(
    r"(send-alert|gather-|-mapt-|cluster-claim|claim-cluster|ipi-install|install-operators"
    r"|configure-cincinnati|firewall|destroy)"
)
# Steps ci-operator runs after the test phase. When the step graph has no phase
# for a step, its name is the only hint, and a failed post step never stopped
# the RHDH step from running.
POST_STEP = re.compile(r"(^gather-|send-alert|-delete$|destroy|deprovision)")
ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")
PHASE_START = re.compile(r"Running multi-stage phase (?P<phase>pre|test|post)\b")
STEP_START = re.compile(r"Running step (?P<step>\S+?)\.?\s*$")
STEP_END = re.compile(r"Step (?P<step>\S+) (?P<outcome>succeeded|failed) after")
ERROR_LINE = re.compile(r"(?:^|[\s\]])(?:ERROR|FATAL)\b|^(?:Error|error):")
WEAK_ERROR_LINE = re.compile(r"\b(?:[Tt]imed out|failed)\b")
PLATFORM_KEYWORDS = (
    ("osd-gcp", "OSD GCP"),
    ("gke", "GKE"),
    ("eks", "EKS"),
    ("aks", "AKS"),
    ("ocp", "OCP"),
)
FAILURE_LOCATION = re.compile(r"^\S+:\d+:\d+\s")
FAILURE_SIGNATURE = re.compile(r"(?:^|[\s:])(?:[A-Za-z]*Error|[A-Za-z]+Exception)\b")


class RunArtifacts:
    """Read one run's artifacts from the public results bucket, with a cache.

    A run keeps everything under its own prefix, in ci-operator's layout:

      finished.json, prowjob.json, prowjob_junit.xml      run level
      artifacts/junit_operator.xml                        one testcase per step
      artifacts/<test>/<step>/build-log.txt               the step that tests RHDH
      artifacts/<test>/<step>/artifacts/reporting/*.txt   RHDH jobs only
      artifacts/<test>/<step>/artifacts/<namespace>/junit-results.xml
      artifacts/<test>/<step>/artifacts/playwright-report/junit-results.xml

    The overlay job has no `reporting/` directory and keeps its one JUnit report
    under `playwright-report/`; every other job writes one report per namespace.
    """

    def __init__(self, job: str, run_id: str, timeout: int = DEFAULT_TIMEOUT) -> None:
        self.job = job
        self.run_id = run_id
        self.timeout = timeout
        self.prefix = f"logs/{job}/{run_id}/"
        self._listings: dict[str, tuple[list[str], list[str]]] = {}
        self._texts: dict[str, str | None] = {}
        self._lock = threading.Lock()

    def listing(self, path: str = "") -> tuple[list[str], list[str]]:
        """Return the directories and files under a run-relative directory."""
        key = path.strip("/")
        with self._lock:
            if key in self._listings:
                return self._listings[key]
        prefix = f"{self.prefix}{key}/" if key else self.prefix
        query = urllib.parse.urlencode({"prefix": prefix, "delimiter": "/", "maxResults": 300})
        status, _, body = http_get(
            f"{GCS}/storage/v1/b/{RESULTS_BUCKET}/o?{query}", timeout=self.timeout
        )
        if status != 200:
            raise RcVerifyError(
                f"the artifact listing for {key or 'the run'} returned HTTP {status}"
            )
        try:
            document = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as error:
            raise RcVerifyError(f"the artifact listing for {key} is unreadable: {error}") from error
        directories = sorted(
            item[len(self.prefix) :]
            for item in document.get("prefixes") or []
            if isinstance(item, str) and item.startswith(self.prefix)
        )
        files = sorted(
            item["name"][len(self.prefix) :]
            for item in document.get("items") or []
            if isinstance(item, dict) and str(item.get("name") or "").startswith(self.prefix)
        )
        result = (directories, files)
        with self._lock:
            self._listings[key] = result
        return result

    def text(self, path: str) -> str | None:
        """Return one artifact as text, or None when the run did not write it."""
        key = path.strip("/")
        with self._lock:
            if key in self._texts:
                return self._texts[key]
        status, _, body = http_get(
            f"{GCS}/{RESULTS_BUCKET}/{self.prefix}{key}", timeout=self.timeout
        )
        value = body.decode("utf-8", "replace") if status == 200 else None
        with self._lock:
            self._texts[key] = value
        return value


def run_artifacts_for(timeout: int = DEFAULT_TIMEOUT):
    """Return the artifact factory `triage` uses, with the request timeout bound."""

    def build(job: str, run_id: str) -> RunArtifacts:
        return RunArtifacts(job, run_id, timeout)

    return build


def run_summary(run: dict) -> dict:
    """The run fields every triage row carries, whether or not the run has them."""
    return {key: run.get(key) for key in ("id", "started", "duration", "result", "url", "verdict")}


def _directory_name(path: str) -> str:
    return path.rstrip("/").rsplit("/", 1)[-1]


def _first_line(value: str, limit: int = 200) -> str:
    for line in value.splitlines():
        line = " ".join(line.split())
        if line:
            return line[:limit]
    return ""


def junit_document(text: str):
    """Parse a JUnit document, naming the artifact rather than raising a traceback."""
    try:
        return ET.fromstring(text)
    except ET.ParseError as error:
        raise RcVerifyError(f"unreadable JUnit XML: {error}") from error


def failure_message(element) -> str:
    """Return the one-line failure a JUnit `<failure>` or `<error>` carries.

    Playwright writes the real error into the `message` attribute from 1.60 on.
    Before that the attribute is `file:line:column title`, and the error sits in
    the element text, so the first line that looks like an exception wins.
    """
    message = (element.get("message") or "").strip()
    if message and not FAILURE_LOCATION.match(message):
        return _first_line(message)
    for line in (element.text or "").splitlines():
        stripped = line.strip()
        if stripped and FAILURE_SIGNATURE.search(stripped):
            return _first_line(stripped)
    return _first_line(message or element.text or "")


def test_identity(test: dict) -> str:
    """Return a key that names the same test in two runs of the same job."""
    return f"{test.get('project') or ''}/{test.get('file') or ''}::{test.get('title') or ''}"


def _flaky_testcase(case) -> bool:
    """Report whether a passing testcase failed an attempt first.

    Playwright 1.60 emits `flakyFailure`/`flakyError`; older versions only leave
    the failed attempt in `system-out` as `Retry #1` and as `-retry1` attachment
    paths. Neither is a `<failure>`, so a retried pass is not a failing test.
    """
    if case.find("flakyFailure") is not None or case.find("flakyError") is not None:
        return True
    output = case.find("system-out")
    text = (output.text if output is not None else "") or ""
    return "Retry #" in text or "-retry1" in text


def parse_junit(text: str, project: str | None = None) -> dict:
    """Split a Playwright JUnit document into failing, flaky, and passing tests."""
    root = junit_document(text)
    failed: list[dict] = []
    flaky: list[dict] = []
    passed: set[str] = set()
    for suite in root.iter("testsuite"):
        suite_name = suite.get("name") or ""
        suite_project = suite.get("hostname") or project
        for case in suite.findall("testcase"):
            entry = {
                "title": case.get("name") or "",
                "file": case.get("classname") or suite_name,
                "project": suite_project,
            }
            failures = [child for child in case if child.tag in {"failure", "error"}]
            if failures:
                failed.append({**entry, "message": failure_message(failures[0])})
            elif _flaky_testcase(case):
                flaky.append(entry)
            else:
                passed.add(test_identity(entry))
    return {"failed": failed, "flaky": flaky, "passed": passed}


def _junit_project(path: str, step: str) -> str | None:
    """Name the directory a JUnit report sits in when Playwright did not."""
    name = path.split(f"{step}/artifacts/", 1)[-1].split("/", 1)[0]
    return None if name.startswith("junit-results") or name == "playwright-report" else name


def collect_junit(artifacts: RunArtifacts, step: str) -> dict:
    """Parse every JUnit report the candidate step wrote."""
    directories, files = artifacts.listing(f"{step}/artifacts/")
    names = {_directory_name(directory) for directory in directories}
    if "playwright-report" in names:
        paths = [f"{step}/artifacts/playwright-report/junit-results.xml"]
    else:
        paths = [
            f"{step}/artifacts/{name}/junit-results.xml"
            for name in sorted(names)
            if name != "reporting"
        ]
    if f"{step}/artifacts/junit-results.xml" in files:
        paths.append(f"{step}/artifacts/junit-results.xml")
    merged = {"failed": [], "flaky": [], "passed": set(), "sources": []}
    for path in paths:
        text = artifacts.text(path)
        if text is None:
            continue
        parsed = parse_junit(text, _junit_project(path, step))
        merged["sources"].append(path)
        merged["failed"].extend(parsed["failed"])
        merged["flaky"].extend(parsed["flaky"])
        merged["passed"] |= parsed["passed"]
    seen: set[str] = set()
    unique = []
    for test in merged["failed"]:
        identity = test_identity(test)
        if identity not in seen:
            seen.add(identity)
            unique.append(test)
    merged["failed"] = unique
    return merged


def failed_steps(artifacts: RunArtifacts) -> list[str] | None:
    """Return the failed ci-operator steps, or None when the step graph is absent."""
    text = artifacts.text("artifacts/junit_operator.xml")
    if text is None:
        return None
    steps = []
    for case in junit_document(text).iter("testcase"):
        if case.find("failure") is None and case.find("error") is None:
            continue
        name = case.get("name") or ""
        if name.startswith("Run multi-stage step "):
            steps.append(name[len("Run multi-stage step ") :])
    return steps


def step_graph(text: str | None, test: str | None) -> list[dict] | None:
    """Read the ordered steps, their phase, and their outcome from ci-operator's log.

    The run-level build log names every step it ran, including one whose pod
    never started and so left no artifacts and no step-graph testcase. Returns
    None when there is no log or it names no step.
    """
    if not text or not test:
        return None
    prefix = f"{test}-"
    phase: str | None = None
    steps: dict[str, dict] = {}
    for raw in text.splitlines():
        line = ANSI_ESCAPE.sub("", raw).strip()
        match = PHASE_START.search(line)
        if match:
            phase = match.group("phase")
            continue
        match = STEP_START.search(line)
        if match and match.group("step").startswith(prefix):
            name = match.group("step")[len(prefix) :]
            steps.setdefault(name, {"step": name, "phase": phase, "failed": False})
            continue
        match = STEP_END.search(line)
        if match and match.group("step").startswith(prefix):
            name = match.group("step")[len(prefix) :]
            entry = steps.setdefault(name, {"step": name, "phase": phase, "failed": False})
            entry["failed"] = match.group("outcome") == "failed"
    return list(steps.values()) or None


def candidate_step(
    job: str, artifacts: RunArtifacts, graph: list[dict] | None = None
) -> tuple[str | None, list[str]]:
    """Find the step that tests the candidate under the run's test directory.

    The step graph decides when it is available: the candidate is the RHDH step
    of the test phase, even when its pod never started and it left no artifact
    directory. Without the graph, the first RHDH step that is not a
    provisioning, reporting, or teardown step is taken.
    """
    test = job_test_name(job)
    if test is None:
        return None, []
    directories, _ = artifacts.listing(f"artifacts/{test}")
    steps = [directory.rstrip("/") for directory in directories]
    for entry in graph or []:
        if entry["phase"] == "test" and entry["step"].startswith("redhat-developer-rhdh-"):
            return f"artifacts/{test}/{entry['step']}", steps
    candidates = [
        step
        for step in steps
        if step.rsplit("/", 1)[-1].startswith("redhat-developer-rhdh-")
        and not PROVISIONING_STEP.search(step.rsplit("/", 1)[-1])
        and not POST_STEP.search(step.rsplit("/", 1)[-1])
    ]
    return (candidates[0] if candidates else None), steps


def last_error_line(text: str | None) -> str | None:
    """Return the last line of a step log that reads like the error it died on.

    An explicit `ERROR`/`FATAL`/`error:` line wins over a looser "failed" or
    "timed out" one, and structured JSON log records are skipped: they mention
    "failed" in field values far more often than they report the failure.
    """
    if not text:
        return None
    lines = [ANSI_ESCAPE.sub("", raw).strip() for raw in text.splitlines()[-300:]]
    lines = [line for line in lines if line and '{"' not in line]
    for pattern in (ERROR_LINE, WEAK_ERROR_LINE):
        for line in reversed(lines):
            if pattern.search(line):
                return _first_line(line)
    return None


def deployment_status(artifacts: RunArtifacts, step: str) -> dict:
    """Read the per-namespace deployment and test counters an RHDH job writes."""

    def lines(name: str) -> list[str]:
        text = artifacts.text(f"{step}/artifacts/reporting/{name}")
        return [line.strip() for line in (text or "").splitlines() if line.strip()]

    namespaces = lines("STATUS_DEPLOYMENT_NAMESPACE.txt")
    deploy_flags = lines("STATUS_FAILED_TO_DEPLOY.txt")
    counts = lines("STATUS_NUMBER_OF_TEST_FAILED.txt")
    failed_namespaces = [
        namespace for namespace, flag in zip(namespaces, deploy_flags) if flag.lower() == "true"
    ]
    return {
        "namespaces": namespaces,
        "deploy_failed": bool(failed_namespaces),
        "failed_namespaces": failed_namespaces,
        "test_failures": counts,
    }


def run_timed_out(artifacts: RunArtifacts) -> bool:
    """Report whether Prow's own testcase says the process hit the job timeout."""
    text = artifacts.text("prowjob_junit.xml")
    if text is None:
        return False
    try:
        root = junit_document(text)
    except RcVerifyError:
        return False
    for case in root.iter("testcase"):
        if (case.get("name") or "") != TIMEOUT_TESTCASE:
            continue
        failures = case.findall("failure") + case.findall("error")
        body = " ".join((item.text or "") + (item.get("message") or "") for item in failures)
        return bool(failures) and "timeout" in body.lower()
    return False


def deployed_candidate(artifacts: RunArtifacts, step: str, repo_key: str) -> bool | None:
    """Report whether the step log shows RHDH being deployed, None when unknown.

    The rhdh jobs log `Using image:` right before the Helm or Operator install,
    and its absence is the tell for a cluster that never got an RHDH instance.
    The overlay job installs through its own harness and never logs that line,
    so there the line proves nothing.
    """
    if repo_key == "overlays":
        return None
    log = artifacts.text(f"{step}/build-log.txt")
    if log is None:
        return None
    return "Using image:" in log


def failed_step_phases(
    graph: list[dict] | None, steps: list[str] | None, candidate: str | None
) -> list[dict] | None:
    """Return the failed steps in run order, each with the phase it ran in.

    The run log's step graph is authoritative. Without it the step-graph JUnit
    names the failed steps but not their phase, so the name decides: a post
    step (gather, alert, teardown) ran after the test, the candidate is the test,
    and anything else is taken to have run before it.
    """
    if graph is not None:
        return [
            {"step": entry["step"], "phase": entry["phase"] or "unknown"}
            for entry in graph
            if entry["failed"]
        ]
    if steps is None:
        return None
    failed = []
    for name in steps:
        if name == candidate:
            phase = "test"
        elif POST_STEP.search(name):
            phase = "post"
        else:
            phase = "pre"
        failed.append({"step": name, "phase": phase})
    return failed


def run_stage(
    *,
    step: str | None,
    failed: list[dict] | None,
    junit: dict,
    timed_out: bool,
    deploy_failed: bool,
    deployed: bool | None,
    last_error: str | None = None,
    step_ran: bool = True,
) -> tuple[str, str]:
    """Name the stage a run died in, evidence first.

    A failing test beats everything: it is the only evidence that the build was
    exercised and judged. The entrypoint timeout comes next because a truncated
    log has no failure to read. A deployment that never became ready is a stage
    of its own. A step that failed before the RHDH step means the job never got
    to the build; the RHDH step failing without a test result is `setup`; and a
    failed post step (gather, alert, teardown) never stopped the test.
    """
    step_name = step.rsplit("/", 1)[-1] if step else None
    failed = failed or []
    before = [
        entry
        for entry in failed
        if entry["step"] != step_name and entry["phase"] in {"pre", "test", "unknown"}
    ]
    candidate_failed = step_name is not None and any(entry["step"] == step_name for entry in failed)
    post = [entry["step"] for entry in failed if entry["phase"] == "post"]
    if junit["failed"]:
        return "test", f"{len(junit['failed'])} failing test(s) in the JUnit report"
    if timed_out:
        return "timeout", "the entrypoint testcase reports the job timeout"
    if deploy_failed:
        return "deploy", "RHDH did not become ready in every namespace"
    if before:
        first = before[0]
        return (
            "infra",
            f"{first['step']} failed in the {first['phase']} phase, before the RHDH step "
            "could test the build",
        )
    if step is not None and candidate_failed and not step_ran:
        return (
            "infra",
            f"{step_name} failed without writing any artifact; its pod never ran the tests",
        )
    if step is not None and candidate_failed and deployed is False:
        return "infra", "the step log never showed RHDH being deployed"
    if step is not None and candidate_failed:
        reason = "the RHDH step failed before any test reported a result"
        return "setup", f"{reason}: {last_error}" if last_error else reason
    if step is None and failed:
        return "infra", "the RHDH test step never ran"
    if post:
        return (
            "infra",
            f"only post steps failed ({', '.join(post)}); the RHDH step itself did not fail",
        )
    return "unknown", "no failing test, timeout, or provisioning failure was found"


def analyze_run(job: str, run: dict, artifacts: RunArtifacts, repo_key: str) -> dict:
    """Collect the facts one failed run's artifacts carry about its failure."""
    steps = failed_steps(artifacts)
    graph = step_graph(artifacts.text("build-log.txt"), job_test_name(job))
    step, listed = candidate_step(job, artifacts, graph)
    step_name = step.rsplit("/", 1)[-1] if step else None
    step_ran = step is not None and step in listed
    failed = failed_step_phases(graph, steps, step_name)
    junit = {"failed": [], "flaky": [], "passed": set(), "sources": []}
    reporting = None
    if step_ran:
        junit = collect_junit(artifacts, step)
        directories, _ = artifacts.listing(f"{step}/artifacts")
        if "reporting" in {_directory_name(directory) for directory in directories}:
            reporting = deployment_status(artifacts, step)
    timed_out = run_timed_out(artifacts)
    deployed = deployed_candidate(artifacts, step, repo_key) if step_ran else None
    deploy_failed = bool(reporting and reporting["deploy_failed"])
    last_error = None
    if step_ran and not junit["failed"]:
        last_error = last_error_line(artifacts.text(f"{step}/build-log.txt"))
    stage, reason = run_stage(
        step=step,
        failed=failed,
        junit=junit,
        timed_out=timed_out,
        deploy_failed=deploy_failed,
        deployed=deployed,
        last_error=last_error,
        step_ran=step_ran,
    )
    return {
        "stage": stage,
        "stage_reason": reason,
        "timed_out": timed_out,
        "deploy_failed": deploy_failed,
        "deploy_namespaces": (reporting or {}).get("failed_namespaces") or [],
        "failed_steps": [entry["step"] for entry in failed or []],
        "failed_tests": junit["failed"],
        "flaky_tests": junit["flaky"],
        "junit_sources": junit["sources"],
    }


def collect_run_tests(job: str, run_id: str, make_artifacts) -> dict | None:
    """Read one run's JUnit report alone; None when the run wrote none."""
    artifacts = make_artifacts(job, run_id)
    step, _ = candidate_step(job, artifacts)
    if step is None:
        return None
    junit = collect_junit(artifacts, step)
    return junit if junit["sources"] else None


def history_streak(history: list[dict], limit: int, anchor: dict | None = None) -> dict:
    """Count the failure streak that ends at *anchor*, or at the newest run."""
    runs = sorted(history, key=lambda run: run.get("started") or "", reverse=True)
    if anchor is not None:
        runs = [run for run in runs if (run.get("started") or "") <= (anchor.get("started") or "")]
    runs = runs[: max(1, limit)]
    failures: list[dict] = []
    last_success = None
    considered = 0
    for run in runs:
        result = (run.get("result") or "").upper()
        if result in {"", "PENDING"}:
            continue
        considered += 1
        if result == "SUCCESS":
            last_success = {
                "id": run.get("id"),
                "started": run.get("started"),
                "url": run.get("url"),
            }
            break
        failures.append(run)
    return {
        "consecutive_failures": len(failures),
        "failing_since": failures[-1].get("started") if failures else None,
        "failing_run_id": failures[-1].get("id") if failures else None,
        "last_success": last_success,
        "failures_in_history": f"{len(failures)}/{considered}",
        "history_window": len(runs),
        # The history window filled up without a pass, so the streak is at least
        # this long and began at or before `failing_since`.
        "capped": bool(failures) and last_success is None and len(runs) >= max(1, limit),
    }


def rc_onset(
    window_runs: list[dict], streak: dict, pushed_at: str | None = None
) -> tuple[str, str]:
    """Classify when the current streak began relative to the first RC run.

    Returns a state and a reason. `with-rc` means the streak started at the
    first run that used the RC; `before-rc` means it predates that run;
    `after-rc` means the streak began later than that run — a regression after
    the RC arrived, not a pre-existing failure. A job whose logs prove no build
    is compared with *pushed_at*, the earliest Quay push of the announced
    builds: a streak older than the build cannot have been caused by it.
    `unknown` is the honest answer when neither comparison is possible.
    """
    if not streak["consecutive_failures"]:
        return "unknown", "the job has no failure in the streak to date"
    rc_runs = [run for run in window_runs if used_rc(run)]
    if not rc_runs:
        failure_at = _optional_time(streak.get("failing_since"))
        pushed = _optional_time(pushed_at)
        if failure_at is not None and pushed is not None and failure_at < pushed:
            return (
                "before-rc",
                f"the streak began before the RC builds were pushed to Quay ({pushed_at})",
            )
        return "unknown", "no run in the scan window proved an RC component"
    first_rc = min(rc_runs, key=lambda run: run.get("started") or "")
    if streak.get("failing_run_id") == first_rc.get("id"):
        return "with-rc", f"the streak began with {first_rc['id']}, the first run that used the RC"
    failure_at = _optional_time(streak.get("failing_since"))
    rc_at = _optional_time(first_rc.get("started"))
    if failure_at is None or rc_at is None:
        return "unknown", "the failure or RC start time could not be read"
    if failure_at < rc_at:
        return "before-rc", "the failures predate the first run that used the RC"
    return "after-rc", "the failures began after the RC build first ran"


def triage_targets(entry: dict) -> tuple[dict | None, dict | None]:
    """Pick the failed run to triage, and a later failed run to report beside it.

    The run that used the RC is the one a verdict is about. A failed latest run
    that itself proved RC components is triaged as is. Otherwise a failed best
    run that proved RC components comes first, with the latest run as the second
    element when it failed too. Failing both, the latest failed run is triaged,
    then a failed best run.
    """
    runs = [
        run
        for run in entry.get("runs") or []
        if (run.get("result") or "").upper() not in {"", "PENDING"}
    ]
    if not runs:
        return None, None
    runs.sort(key=lambda run: run.get("started") or "", reverse=True)
    latest = runs[0]
    latest_failed = (latest.get("result") or "").upper() in FAILED_RESULTS
    best = entry.get("best_run")
    best_failed = bool(best) and (best.get("result") or "").upper() in FAILED_RESULTS
    if latest_failed and used_rc(latest):
        return latest, None
    if best_failed and used_rc(best):
        later = latest if latest_failed and latest.get("id") != best.get("id") else None
        return best, later
    if latest_failed:
        return latest, None
    if best_failed:
        return best, None
    return None, None


def platform_keyword(short: str) -> str | None:
    """Name the platform and install method as a ticket summary would."""
    for token, label in PLATFORM_KEYWORDS:
        if token not in short:
            continue
        method = "operator" if "operator" in short else "helm" if "helm" in short else ""
        return f"{label} {method} nightly".strip()
    return None


def jql_term(term: str) -> str:
    """Make a term safe inside the double-quoted JQL phrase we emit.

    The length cap applies to the raw term, before escaping: truncating after
    escaping can cut an escape sequence in half and leave a lone trailing
    backslash, which makes the whole JQL unparseable.
    """
    value = " ".join(str(term).split())
    value = re.sub(r"[\x00-\x1f]", " ", value)[:JQL_MAX_TERM_CHARS]
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _describe_block(title: str) -> str | None:
    """Return a test's outermost describe block, without a trailing slot number.

    Only a number after `slot` is dropped: a version such as `PostgreSQL 15`
    names what the block tests.
    """
    parts = [part.strip() for part in title.split(" › ") if part.strip()]
    if len(parts) < 2:
        return None
    return re.sub(r"(\bslot)\s+\d+$", r"\1", parts[0], flags=re.IGNORECASE) or None


def _spec_name(path: str | None) -> str | None:
    """Return a spec file's name without its directories and extensions."""
    name = (path or "").rsplit("/", 1)[-1]
    name = re.sub(r"(\.spec)?\.[jt]sx?$", "", name)
    return name or None


def jira_search(job_name: str, short: str, repo_key: str, failed_tests: list[dict]) -> dict:
    """Build the search terms and the JQL for open and recently closed ci-fail bugs.

    The full ProwJob name comes first: it names the repository and the branch,
    and a ticket carries it through the pasted Prow link. The bare test name is
    added for rhdh jobs only, because the overlay jobs share it. Broad phrases
    such as "OCP nightly" match every stream's tickets, so they are not used;
    the failing tests narrow the search instead.
    """
    terms: list[str] = []

    def add(term: str | None) -> None:
        if not term:
            return
        value = jql_term(term)
        if value and value not in terms:
            terms.append(value)

    add(job_name if job_name.startswith("periodic-ci-") else None)
    if repo_key != "overlays":
        add(short)
    add(platform_keyword(short))
    projects = sorted({test.get("project") for test in failed_tests if test.get("project")})
    for project in projects[:2]:
        add(project)
    for test in failed_tests[:JQL_MAX_TESTS]:
        title = test.get("title") or ""
        add(title.split(" › ")[-1])
        add(_describe_block(title))
        add(_spec_name(test.get("file")))
    terms = terms[:JQL_MAX_TERMS]
    jql = "project = RHDHBUGS AND labels = ci-fail AND (statusCategory != Done OR resolved >= -30d)"
    if terms:
        clauses = " OR ".join(f'text ~ "\\"{term}\\""' for term in terms)
        jql = f"{jql} AND ({clauses})"
    return {"job": job_name, "terms": terms, "jql": f"{jql} ORDER BY updated DESC"}


def triage_hint(
    *,
    stage: str,
    failed_tests: list[dict],
    flaky_tests: list[dict],
    streak: dict,
    onset_state: str,
    onset_reason: str,
    previous_passed: bool | None,
) -> tuple[str, str]:
    """Suggest what to do with a failure. A suggestion, never a decision.

    A run that died before the suite judged the build is worth a retry, unless
    the job has been failing for a while: a long streak that predates the RC is
    the job's own problem whatever killed the latest run, and any other long
    streak needs a look before anyone retries it.
    """
    consecutive = streak["consecutive_failures"]
    if stage in {"infra", "timeout", "setup"}:
        length = f"{'at least ' if streak.get('capped') else ''}{consecutive} runs in a row"
        if consecutive >= STREAK_ACKNOWLEDGE_MIN and onset_state == "before-rc":
            return (
                "acknowledge-candidate",
                f"the latest run died in the {stage} stage, but the job has failed {length} "
                "since before the RC; it is broken independently of this build",
            )
        if consecutive >= STREAK_ACKNOWLEDGE_MIN and onset_state == "with-rc":
            return (
                "unclear",
                f"the job has failed {length} since the RC first ran, the latest in the "
                f"{stage} stage; check whether the RC breaks the setup before retrying",
            )
        if consecutive >= STREAK_ACKNOWLEDGE_MIN:
            return (
                "unclear",
                f"the job has failed {length}, the latest in the {stage} stage, and "
                f"{onset_reason}; find what keeps breaking it before retrying",
            )
        return "retrigger", f"the run died in the {stage} stage, before the suite judged the build"
    if not failed_tests:
        if flaky_tests:
            return "retrigger", "every test that failed passed on retry"
        if consecutive >= 2 and onset_state == "with-rc":
            return "possible-blocker", "the job has failed since the RC build first ran"
        if consecutive >= 2 and onset_state == "before-rc":
            return "acknowledge-candidate", "the job keeps failing and the streak predates the RC"
        return "unclear", f"the run failed without a failing test to name; {onset_reason}"
    consistent = any(test["recurring"] for test in failed_tests)
    if consecutive <= 1:
        if previous_passed:
            return "retrigger", "the same tests passed in the previous run"
        if onset_state == "after-rc":
            return "unclear", onset_reason
        return "unclear", "the first failure in the history window, with no earlier pass"
    if onset_state == "with-rc" and consistent:
        return "possible-blocker", "the same failures began when the RC build first ran"
    if onset_state == "before-rc" and consistent:
        return (
            "acknowledge-candidate",
            "the same failures repeat and the streak predates the RC",
        )
    if onset_state == "after-rc":
        return "unclear", onset_reason
    return "unclear", "the failure repeats, but its onset cannot be tied to the RC"


def relevance_index(plan_report: dict | None) -> dict[tuple[str, str], object]:
    """Index a plan's `relevant` flag by repository and job name.

    `plan` emits one entry per scan job, so a group member carries its own
    `relevant` and `group`; no member lookup is needed here.
    """
    index: dict[tuple[str, str], object] = {}
    for job in (plan_report or {}).get("jobs") or []:
        if not isinstance(job, dict) or not job.get("repo"):
            continue
        name = job.get("name")
        if isinstance(name, str) and name:
            index[(job["repo"], name)] = job.get("relevant")
    return index


def _row_tests(job: str, run: dict, make_artifacts) -> dict | None:
    """Read a run's tests, swallowing an unreadable one: recurrence is optional."""
    try:
        return collect_run_tests(job, run["id"], make_artifacts)
    except (RcVerifyError, ValueError, KeyError, TypeError):
        return None


def triage_row(
    entry: dict,
    run: dict,
    *,
    job: str,
    history: list[dict],
    history_limit: int,
    relevant: object,
    analysis: dict,
    make_artifacts,
    pushed_at: str | None = None,
) -> dict:
    """Assemble one triage row from the analysis and the job history."""
    streak = history_streak(history, history_limit, anchor=run)
    failed_tests = analysis["failed_tests"]
    ordered = sorted(history, key=lambda item: item.get("started") or "", reverse=True)
    previous = [
        item
        for item in ordered
        if item.get("id") != run.get("id")
        and (item.get("started") or "") < (run.get("started") or "")
    ]
    counts: dict[str, int] = {}
    # A streak is one count, but its runs can have died for different reasons:
    # record how many of the inspected failures had a failing test at all.
    causes = {
        "failing_tests": 1 if failed_tests else 0,
        "no_failing_test": 0 if failed_tests else 1,
    }
    for older in [
        item for item in previous if (item.get("result") or "").upper() in FAILED_RESULTS
    ][:TRIAGE_RECURRENCE_RUNS]:
        older_tests = _row_tests(job, older, make_artifacts)
        if older_tests is None or not older_tests["failed"]:
            causes["no_failing_test"] += 1
            continue
        causes["failing_tests"] += 1
        for test in older_tests["failed"]:
            identity = test_identity(test)
            counts[identity] = counts.get(identity, 0) + 1
    streak["causes"] = causes
    for test in failed_tests:
        identity = test_identity(test)
        test["runs"] = counts.get(identity, 0) + 1
        test["recurring"] = test["runs"] >= 2
        test["new"] = not test["recurring"]

    previous_passed: bool | None = None
    before = previous[0] if previous else None
    if before is not None and (before.get("result") or "").upper() == "SUCCESS" and failed_tests:
        older_tests = _row_tests(job, before, make_artifacts)
        if older_tests is not None:
            previous_passed = all(
                test_identity(test) in older_tests["passed"] for test in failed_tests
            )

    onset_state, onset_reason = rc_onset(entry.get("runs") or [], streak, pushed_at)
    started_with_rc = {"with-rc": True, "before-rc": False}.get(onset_state)
    hint, reason = triage_hint(
        stage=analysis["stage"],
        failed_tests=failed_tests,
        flaky_tests=analysis["flaky_tests"],
        streak=streak,
        onset_state=onset_state,
        onset_reason=onset_reason,
        previous_passed=previous_passed,
    )
    return {
        "repo": entry["repo"],
        "repo_key": entry["repo_key"],
        "job": job,
        "name": entry["name"],
        "relevant": relevant,
        "run": run_summary(run),
        "stage": analysis["stage"],
        "stage_reason": analysis["stage_reason"],
        "timed_out": analysis["timed_out"],
        "deploy_failed": analysis["deploy_failed"],
        "deploy_namespaces": analysis.get("deploy_namespaces") or [],
        "failed_steps": analysis["failed_steps"],
        "failed_tests": failed_tests,
        "flaky_tests": analysis["flaky_tests"],
        "streak": streak,
        "started_with_rc": started_with_rc,
        "rc_onset": onset_state,
        "started_with_rc_reason": onset_reason,
        "jira": jira_search(job, entry["name"], entry["repo_key"], failed_tests),
        "hint": hint,
        "reason": reason,
    }


def triage(
    announcement: dict,
    scan_report: dict,
    *,
    plan_report: dict | None = None,
    history: int = DEFAULT_HISTORY,
    prow: Prow,
    timeout: int = DEFAULT_TIMEOUT,
    make_artifacts=None,
) -> dict:
    """Triage every job whose latest or best run failed, one row per job."""
    make_artifacts = make_artifacts or run_artifacts_for(timeout)
    problems: list[str] = []
    relevant = relevance_index(plan_report)
    if not scan_report.get("jobs"):
        problems.append("the scan reported no jobs, so there is no failure to triage")

    pushed = [
        (moment, value)
        for value in (scan_report.get("pushed") or {}).values()
        if (moment := _optional_time(value)) is not None
    ]
    pushed_at = min(pushed)[1] if pushed else None

    targets: list[tuple[dict, dict, dict | None]] = []
    for entry in scan_report.get("jobs") or []:
        run, later = triage_targets(entry)
        if run is not None:
            targets.append((entry, run, later))

    def analyze(job: str, entry: dict, run: dict, row_problems: list[str]) -> dict:
        try:
            return analyze_run(
                job, run, make_artifacts(job, run["id"]), entry.get("repo_key") or "rhdh"
            )
        except (RcVerifyError, ValueError, KeyError, TypeError) as error:
            row_problems.append(f"{job} run {run['id']}: {error}")
            return {
                "stage": "unknown",
                "stage_reason": f"the run's artifacts could not be read: {error}",
                "timed_out": False,
                "deploy_failed": False,
                "deploy_namespaces": [],
                "failed_steps": [],
                "failed_tests": [],
                "flaky_tests": [],
            }

    def collect(target: tuple[dict, dict, dict | None]) -> dict:
        entry, run, later = target
        job = full_job_name(entry["repo"], announcement["branch"], entry["name"])
        row_problems: list[str] = []
        try:
            history_runs = prow.job_history(job)
        except (RcVerifyError, ValueError) as error:
            history_runs = []
            row_problems.append(f"{job}: the job history is unreadable: {error}")
        analysis = analyze(job, entry, run, row_problems)
        latest = None
        if later is not None:
            later_analysis = analyze(job, entry, later, row_problems)
            latest = {
                "run": run_summary(later),
                "stage": later_analysis["stage"],
                "stage_reason": later_analysis["stage_reason"],
                "failed_tests": len(later_analysis["failed_tests"]),
            }
        try:
            row = triage_row(
                entry,
                run,
                job=job,
                history=history_runs,
                history_limit=history,
                relevant=relevant.get((entry["repo"], entry["name"])),
                analysis=analysis,
                make_artifacts=make_artifacts,
                pushed_at=pushed_at,
            )
            row["latest"] = latest
        except (RcVerifyError, ValueError, KeyError, TypeError) as error:
            row = {
                "repo": entry.get("repo"),
                "repo_key": entry.get("repo_key"),
                "job": job,
                "name": entry.get("name"),
                "relevant": relevant.get((entry.get("repo"), entry.get("name"))),
                "run": run_summary(run),
                "stage": "unknown",
                "stage_reason": f"the row could not be assembled: {error}",
                "timed_out": False,
                "deploy_failed": False,
                "deploy_namespaces": [],
                "failed_steps": [],
                "failed_tests": [],
                "flaky_tests": [],
                "streak": history_streak([], 1),
                "started_with_rc": None,
                "rc_onset": "unknown",
                "started_with_rc_reason": "the row could not be assembled",
                "jira": jira_search(job, entry.get("name") or "", entry.get("repo_key") or "", []),
                "hint": "unclear",
                "reason": "the row could not be assembled",
                "latest": latest,
            }
            row_problems.append(f"{job} run {run['id']}: {error}")
        return {"row": row, "problems": row_problems}

    rows: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=TRIAGE_WORKERS) as pool:
        for result in pool.map(collect, targets):
            rows.append(result["row"])
            problems.extend(result["problems"])
    for problem in problems:
        print(f"[WARN] {problem}", file=sys.stderr)
    return {
        "version": announcement["version"],
        "branch": announcement["branch"],
        "rows": rows,
        "problems": problems,
    }


def render_triage_table(report: dict) -> str:
    """Render the failure triage table."""
    lines = [
        "| Job | Relevant | Result | Stage | Failing for | Recurring | Started with RC | Hint | Link |",
        "|:--|:--|:--|:--|:--|:--|:--|:--|:--|",
    ]
    labels = {True: "yes", False: "no", None: "—"}
    onsets = {"with-rc": "yes", "before-rc": "no", "after-rc": "after", "unknown": "?"}
    notes: list[str] = []
    for row in report["rows"]:
        streak = row["streak"]
        capped = streak.get("capped")
        failing = f"{'≥' if capped else ''}{streak['consecutive_failures']} run(s)"
        if streak.get("failing_since"):
            failing += f" since {'≤ ' if capped else ''}{streak['failing_since']}"
        latest = row.get("latest")
        if latest:
            notes.append(
                f"{row['repo_key']}/{row['name']}: the row is the RC run; the latest run "
                f"{latest['run']['url']} also failed ({latest['stage']}: {latest['stage_reason']})"
            )
        if row["failed_tests"]:
            recurring = sum(1 for test in row["failed_tests"] if test.get("recurring"))
            recurring_text = f"{recurring}/{len(row['failed_tests'])}"
        else:
            recurring_text = "—"
        onset = onsets.get(row.get("rc_onset"), labels.get(row["started_with_rc"], "?"))
        lines.append(
            f"| {row['repo_key']}/{row['name']} | {labels.get(row['relevant'], '—')} | "
            f"{row['run']['result']} | {row['stage']} | {failing} | {recurring_text} | "
            f"{onset} | {row['hint']} | {row['run']['url']} |"
        )
    for note in notes:
        lines.append(f"\n> {note}")
    for problem in report.get("problems") or []:
        lines.append(f"\n> {problem}")
    return "\n".join(lines)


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


def _covering_row(report: dict, job: dict) -> dict | None:
    """Return the requirement that covers a scanned job, or None."""
    for row in report["required"]:
        if row["repo"] == job["repo"] and job["name"] in row["members"]:
            return row
    return None


def render_plan_table(report: dict) -> str:
    """Render every scanned job with its relevance, plus the trigger for each gap."""
    lines = [
        "| Relevant | Status | Job | Group | Run result | Trigger |",
        "|:--|:--|:--|:--|:--|:--|",
    ]
    icons = {"ok": "✅", "partial-only": "◐", "missing": "⛔"}
    repo_key = {repo: key for key, repo in REPOS.items()}
    warnings: list[str] = []
    for job in report["jobs"]:
        row = _covering_row(report, job)
        relevant = "yes" if job["relevant"] else "no · informational"
        if job["relevant"]:
            status = f"{icons.get(job['status'], '?')} {job['status']}"
        else:
            # An informational job is not a gap; show what it did, never a
            # missing icon beside "no · informational".
            state = f"{job['verdict']} ({job['result']})" if job["result"] else job["verdict"]
            status = f"ℹ️ informational · {state or 'no run'}"
        run_text = (
            f"{job['verdict']} ({job['result']}) {job['url']}"
            if job["result"]
            else f"{job['verdict'] or 'no run'}"
        )
        running = job.get("running") or {}
        if running.get("url"):
            run_text += f" · ⏳ in flight {running['url']}"
        trigger = "—"
        if row is not None and row["status"] != "ok":
            entry = row["trigger"]
            for warning in entry.get("warnings") or []:
                if warning not in warnings:
                    warnings.append(warning)
            if entry.get("blocked"):
                trigger = f"⛔ blocked: {entry.get('blocked_reason')}"
            elif entry["job"].endswith(f"-{job['name']}"):
                trigger = f"`{entry['command']}`"
        note = " ⚠ shared cluster" if is_shared_cluster(job["name"]) else ""
        lines.append(
            f"| {relevant} | {status} | {repo_key.get(job['repo'], job['repo'])}/{job['name']} | "
            f"{job['group'] or '—'} | {run_text} | {trigger}{note} |"
        )
    for warning in warnings:
        lines.append(f"\n> ⚠ {warning}")
    for problem in report.get("problems") or []:
        lines.append(f"\n> {problem}")
    if not report.get("ok"):
        count = len(report.get("open") or [])
        lines.append(f"\n> Not covered yet: {count} open item(s), listed under `open` in the JSON.")
    return "\n".join(lines)


def render_smoke_env(values: dict) -> str:
    """Render smoke inputs as shell assignments, with the notes as comments."""
    lines = [
        f"{key}={shlex.quote(value if value is not None else '')}"
        for key, value in values.items()
        if key != "NOTES"
    ]
    lines.extend(f"# {note}" for note in values.get("NOTES") or [])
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


def _require_complete(announcement: dict) -> None:
    """Refuse an announcement that `parse` did not report as complete.

    Both parsers always set `complete`, so a missing key means the JSON did not
    come from this script; failing open there would verify a hand-built half
    announcement.
    """
    if announcement.get("complete") is True:
        return
    missing = "; ".join(announcement.get("missing") or [])
    if not missing:
        raise RcVerifyError(
            "The announcement has no completeness report. Re-run `rc_verify.py parse` "
            "(or `parse --normalized`) to rebuild it before this step."
        )
    raise RcVerifyError(
        f"The announcement is incomplete ({missing}). Read the message, write the missing "
        "values into a normalized JSON, and run `rc_verify.py parse --normalized` before "
        "this step."
    )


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
  rc_verify.py scan --announcement /tmp/rc.json --format table
  rc_verify.py plan --announcement /tmp/rc.json --scan /tmp/scan.json --preflight /tmp/preflight.json
  rc_verify.py smoke-inputs --announcement /tmp/rc.json --format env
  rc_verify.py sanity --announcement /tmp/rc.json

Every subcommand is read-only. Triggering a job, commenting on the sanity issue,
and dispatching a workflow are separate writes that go through /mutation-gate.
""",
    )
    subcommands = parser.add_subparsers(dest="command", required=True)

    parse_command = subcommands.add_parser("parse", help="Parse an RC announcement into JSON.")
    parse_source = parse_command.add_mutually_exclusive_group()
    parse_source.add_argument(
        "--file", help="Announcement text file. Reads stdin when omitted or '-'."
    )
    parse_source.add_argument(
        "--normalized",
        metavar="FILE",
        help=(
            "Agent-written normalized JSON instead of announcement text; '-' reads stdin. "
            "Use it when `parse` reports the message as incomplete."
        ),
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
        "--since",
        help=(
            "Only runs started at or after this ISO 8601 time (default: 6 hours before the "
            f"first Quay push of the announced builds, else {DEFAULT_SINCE_DAYS} days ago)."
        ),
    )
    scan_command.add_argument(
        "--repo",
        choices=("rhdh", "overlays", "both"),
        default="both",
        help="Which repository's nightlies to scan (default: both).",
    )
    scan_command.add_argument(
        "--max-runs",
        type=int,
        default=DEFAULT_MAX_RUNS,
        help=(
            f"Runs to read per job (default: {DEFAULT_MAX_RUNS}): the newest plus the oldest "
            "in the window."
        ),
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
        "--preflight",
        help="JSON from `preflight`; without it no trigger is checked against the tags.",
    )
    plan_command.add_argument(
        "--format", choices=("json", "table"), default="json", help="Output format."
    )

    smoke_command = subcommands.add_parser(
        "smoke-inputs", help="Print the values the Helm and Operator smoke test needs."
    )
    smoke_command.add_argument("--announcement", required=True, help="JSON from `parse`.")
    smoke_command.add_argument(
        "--format", choices=("json", "env"), default="json", help="Output format."
    )

    triage_command = subcommands.add_parser(
        "triage", help="Read the failed runs and report the facts that decide a retry."
    )
    triage_command.add_argument("--announcement", required=True, help="JSON from `parse`.")
    triage_command.add_argument("--scan", required=True, help="JSON from `scan`.")
    triage_command.add_argument(
        "--plan", help="JSON from `plan`; its `relevant` flag is copied onto each row."
    )
    triage_command.add_argument(
        "--history",
        type=int,
        default=DEFAULT_HISTORY,
        help=f"Runs of job history to read behind the window (default: {DEFAULT_HISTORY}).",
    )
    triage_command.add_argument(
        "--format", choices=("json", "table"), default="json", help="Output format."
    )
    triage_command.add_argument(
        "--timeout", type=int, default=DEFAULT_TIMEOUT, help="Per-request timeout."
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
            if args.normalized is not None:
                announcement = parse_normalized(_load_json(args.normalized))
            else:
                announcement = parse_announcement(_read_text(args.file))
            print(json.dumps(announcement, indent=2))
            if not announcement["complete"]:
                print(
                    "[INCOMPLETE] The announcement is missing: "
                    + "; ".join(announcement["missing"]),
                    file=sys.stderr,
                )
                print(
                    "[INCOMPLETE] Read the message yourself, write the missing values into a "
                    "normalized JSON, and rerun: rc_verify.py parse --normalized <file|->. "
                    "Never guess a digest.",
                    file=sys.stderr,
                )
                return EXIT_INCOMPLETE
            return 0

        announcement = _load_json(args.announcement)
        _require_complete(announcement)
        if args.command == "preflight":
            print(json.dumps(preflight(announcement, Quay(args.timeout)), indent=2))
            return 0
        if args.command == "scan":
            since = _since(args.since) if args.since else None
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
            report = plan(
                announcement,
                _load_json(args.scan),
                _load_json(args.preflight) if args.preflight else None,
            )
            if args.format == "table":
                print(render_plan_table(report))
            else:
                print(json.dumps(report, indent=2))
            return 0
        if args.command == "smoke-inputs":
            values = smoke_inputs(announcement)
            if args.format == "env":
                print(render_smoke_env(values))
            else:
                print(json.dumps(values, indent=2))
            return 0
        if args.command == "triage":
            report = triage(
                announcement,
                _load_json(args.scan),
                plan_report=_load_json(args.plan) if args.plan else None,
                history=max(1, args.history),
                prow=Prow(args.timeout),
                timeout=args.timeout,
            )
            if args.format == "table":
                print(render_triage_table(report))
            else:
                print(json.dumps(report, indent=2))
            return 0
        if args.command == "sanity":
            print(json.dumps(sanity(announcement, Quay(args.timeout)), indent=2))
            return 0
    except RcVerifyError as error:
        print(f"[ERROR] {error}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        return 130
    return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
