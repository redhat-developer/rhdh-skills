"""Post-run metrics harvest for one triage run.

Reads the harness session store (read-only), the run's ``packets.json`` and
the spawn ledger, classifies every recorded tool call by operation, skill
and target, and writes:

- ``01-triage/audit/metrics/<KEY>.json`` — the full v5 receipt
- ``01-triage/audit/metrics/<KEY>-triage-metrics.json`` — the sanitized
  receipt a delivery may attach to Jira; one per bug, overwritten by a
  later harvest of the same bug
- ``01-triage/audit/metrics.json`` — the batch rollup

The harvest runs after ``evaluate`` and never blocks triage: a failure on
one bug is recorded in the rollup and the remaining bugs still harvest.
Timings come from the harness store, verdicts and estimates from
``packets.json``; nothing is estimated or invented here.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import urllib.error
import urllib.request
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .comments import is_metrics_receipt_name, metrics_receipt_name
from .report import now_iso, write_json

METRICS_SCHEMA_VERSION = 5
ROLLUP_SCHEMA_VERSION = 1
CORE_SKILL = "rhdh-bug-triage"
SLOW_CALL_MS = 5000

# Token counter keys recognised by schemaVersion 5 receipts. Unknown keys
# from a sidecar are dropped rather than passed through, so a future
# addition here is a deliberate schema change, not a silent passthrough.
_VALID_TOKEN_KEYS = frozenset(("input", "output", "cacheRead", "cacheWrite"))

AUDIT_DIR = ("01-triage", "audit")
METRICS_DIRNAME = "metrics"
LEDGER_NAME = "ledger.jsonl"

# The composition rhdh-bug-triage prescribes for an investigation. Anything
# here that ends a run with no attributed work appears in the receipt under
# ``expectedButNotSeen`` — prescribed-but-unused is a signal, not an absence.
PRESCRIBED_COMPOSITION: Dict[str, str] = {
    "rhdh-context": "resolves the released product version and its repositories",
    "rhdh-jira-api": "authenticated Jira reads through its adapter",
    "rhdh-forge": "read-only GitHub and GitLab inspection",
    "rhdh-plugin-bug-fix": "plugin reproduction help, inspection-only mode",
    "rhdh-jira-authoring": "criteria for judging duplicate leads",
    "rhdh-jira-refine": "refinement hygiene; duplicate leads as inputs",
    "rhdh-jira-update": "routing reads for a Team and Components proposal",
    "prose-editing": "batch-level final pass over the comment drafts",
    "setup-rhdh-skills": "repair path when the Jira adapter is broken",
}

# Every rule maps a tool call to an operation. ``tools`` matches the harness
# tool name, ``patterns`` matches the command text (case-insensitive); the
# first matching rule wins, so order is part of the contract. Tuning the
# classification means editing this table, not the code.
OPERATION_RULES: Tuple[Dict[str, Any], ...] = (
    {"op": "web-read", "tools": ("webfetch", "websearch")},
    {"op": "skill-invoke", "tools": ("skill",)},
    {"op": "run-artifacts", "patterns": (r"/(?:briefs|assessments|evidence|comments)/",)},
    {
        "op": "skill-docs-read",
        "patterns": (r"skills/", r"skill\.md", r"/workflows/", r"/references/"),
    },
    {"op": "jira-read", "patterns": (r"\bacli\b", r"\bjql\b", r"atlassian", r"jira")},
    {
        "op": "github-read",
        "patterns": (
            r"\bgh (?:api|pr|issue|search|release)\b",
            r"github\.com/(?:redhat|backstage)",
        ),
    },
    {"op": "triage-scripts", "patterns": (r"triage\.py",)},
    {
        "op": "verify",
        "patterns": (r"playwright", r"yarn test", r"npm test", r"vitest", r"jest", r"\breproduc"),
    },
    {"op": "scratch-setup", "patterns": (r"\bmkdir\b", r"rm -rf", r"sparse-checkout")},
    {"op": "git-repo", "patterns": (r"\bgit (?:clone|checkout|log|show|fetch|init|diff)\b",)},
    {"op": "build-run", "patterns": (r"\byarn\b", r"\bnpm\b", r"\btsc\b")},
    {
        "op": "code-search",
        "patterns": (
            r"\bgrep\b",
            r"\bsed\b",
            r"\bcat\b",
            r"\bls\b",
            r"\bfind\b",
            r"\bhead\b",
            r"\bwc\b",
        ),
    },
    {"op": "local-file-ops", "tools": ("read", "grep", "glob", "edit", "write")},
)

# Release-record and version-tag walks resolve what actually shipped, which
# is rhdh-context's domain; every other GitHub read is rhdh-forge's.
CONTEXT_COMMAND_RE = re.compile(r"releases/|/tags\?|docs\.redhat")

REPO_TARGET_RE = re.compile(r"repos/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
REPO_SEARCH_RE = re.compile(r"repo:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
REPO_CLONE_RE = re.compile(r"github\.com[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)\.git")
CURL_HOST_RE = re.compile(r'curl -s\w* "?https?://([^/"]+)')
JIRA_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,10}-\d+)\b")
SKILL_DIR_RE = re.compile(r"skills/([a-z0-9-]+)/")
SCRATCH_DIR_RE = re.compile(r"(?:rm -rf |cd /tmp/opencode/)([A-Za-z0-9_.-]+)")
FILE_PATH_RE = re.compile(r"(/[A-Za-z0-9_./-]+\.\w+)")
URL_HOST_RE = re.compile(r"https?://([^/\s\"]+)")

# Targets safe to name in a receipt attached to Jira. Local paths, scratch
# directories and personal file paths never match and are dropped instead.
PUBLIC_TARGET_RES = (
    re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"),
    re.compile(r"^[A-Z][A-Z0-9]{1,10}-\d+$"),
    re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$"),
)


class MetricsError(ValueError):
    """The harvest cannot proceed with the given inputs."""


@dataclass
class CallRecord:
    tool: str
    ms: int
    ran: int
    op: str
    skill: str
    work: Optional[str]
    target: str
    what: str
    failed: bool = False
    i: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {"i": self.i, "tool": self.tool, "ms": self.ms, "what": self.what}


@dataclass
class SessionMetrics:
    session_id: str
    turns: List[Dict[str, Any]] = field(default_factory=list)
    calls: List[CallRecord] = field(default_factory=list)
    wall_ms: int = 0
    turn_ms: int = 0
    tool_ms: int = 0
    queue_ms: int = 0
    tokens: Dict[str, int] = field(default_factory=dict)


def classify_operation(tool: str, command: str) -> str:
    lowered = command.lower()
    for rule in OPERATION_RULES:
        if rule.get("tools") and tool in rule["tools"]:
            return str(rule["op"])
        for pattern in rule.get("patterns", ()):
            if re.search(pattern, lowered):
                return str(rule["op"])
    return "other"


def classify_skill(operation: str, command: str) -> Tuple[str, Optional[str]]:
    """Return (skill, work label); composed skills carry no work label."""
    if operation == "jira-read":
        return "rhdh-jira-api", None
    if operation == "web-read":
        return "rhdh-context", None
    if operation == "github-read":
        if CONTEXT_COMMAND_RE.search(command):
            return "rhdh-context", None
        return "rhdh-forge", None
    return CORE_SKILL, operation


def classify_target(operation: str, tool: str, command: str) -> str:
    if operation == "github-read":
        match = REPO_TARGET_RE.search(command) or REPO_SEARCH_RE.search(command)
        if match:
            return match.group(1)
        match = REPO_CLONE_RE.search(command)
        if match:
            return match.group(1)
        match = CURL_HOST_RE.search(command)
        return match.group(1) if match else "unresolved"
    if operation == "jira-read":
        match = JIRA_KEY_RE.search(command)
        return match.group(1) if match else "jira-unspecified"
    if operation == "skill-docs-read":
        match = SKILL_DIR_RE.search(command)
        return match.group(1) if match else "own-docs"
    if operation == "skill-invoke":
        return "skill-invocation"
    if operation == "web-read":
        match = URL_HOST_RE.search(command)
        return match.group(1) if match else "unresolved"
    if operation in ("run-artifacts", "local-file-ops"):
        match = FILE_PATH_RE.search(command)
        return match.group(1)[-60:] if match else "unresolved"
    match = SCRATCH_DIR_RE.search(command)
    return match.group(1) if match else "unresolved"


def classify(tool: str, command: str) -> CallRecord:
    operation = classify_operation(tool, command)
    skill, work = classify_skill(operation, command)
    target = classify_target(operation, tool, command)
    return CallRecord(
        tool=tool,
        ms=0,
        ran=0,
        op=operation,
        skill=skill,
        work=work,
        target=target,
        what=" ".join(command.split())[:70],
    )


class OpenCodeStore:
    """Read-only access to the harness session store."""

    def __init__(self, path: str):
        store = Path(path)
        if not store.is_file():
            raise MetricsError(f"session store not found: {store}")
        self._conn = sqlite3.connect(f"file:{store}?mode=ro", uri=True)

    def session_ids_for_key(self, key: str) -> List[str]:
        rows = self._conn.execute(
            "select id from session_v2 where title in (?, ?) order by time_created",
            (f"Investigate {key}", f"Retry {key}"),
        ).fetchall()
        return [row[0] for row in rows]

    def load(self, session_id: str) -> SessionMetrics:
        metrics = SessionMetrics(session_id=session_id)
        timestamps: List[int] = []
        for message_id, data in self._conn.execute(
            "select id, data from session_message where session_id=? and type='assistant'",
            (session_id,),
        ):
            message = json.loads(data)
            times = message.get("time") or {}
            if times.get("created") is None or times.get("completed") is None:
                continue
            turn_ms = times["completed"] - times["created"]
            metrics.turns.append({"ms": turn_ms, "calls": []})
            metrics.turn_ms += turn_ms
            timestamps.extend((times["created"], times["completed"]))
            for (part_data,) in self._conn.execute(
                "select data from session_part where message_id=? and type='tool'",
                (message_id,),
            ):
                part = json.loads(part_data)
                part_times = part.get("time") or {}
                if part_times.get("ran") is None or part_times.get("completed") is None:
                    continue
                state = part.get("state") or {}
                inputs = state.get("input") or {}
                command = str(
                    inputs.get("command")
                    or inputs.get("path")
                    or inputs.get("url")
                    or inputs.get("pattern")
                    or (inputs.get("code") or "")[:80]
                    or ""
                )
                record = classify(str(part.get("name") or ""), command)
                record.ms = part_times["completed"] - part_times["ran"]
                record.ran = part_times["ran"]
                record.failed = state.get("status") == "failed"
                metrics.calls.append(record)
                metrics.turns[-1]["calls"].append(record)
                timestamps.extend((part_times["created"], part_times["completed"]))
                if part_times.get("created") is not None:
                    metrics.queue_ms += part_times["ran"] - part_times["created"]
        metrics.tool_ms = sum(call.ms for call in metrics.calls)
        if timestamps:
            metrics.wall_ms = max(timestamps) - min(timestamps)
        row = self._conn.execute(
            "select tokens_input, tokens_output, tokens_cache_read, tokens_cache_write"
            " from session_v2 where id=?",
            (session_id,),
        ).fetchone()
        if row:
            metrics.tokens = {
                "input": row[0] or 0,
                "output": row[1] or 0,
                "cacheRead": row[2] or 0,
                "cacheWrite": row[3] or 0,
            }
        return metrics


def read_ledger(run_root: Path) -> Dict[str, Any]:
    """Parse ``metrics/ledger.jsonl``; unknown events are ignored, not fatal.

    Recognized events::

        {"event": "bug.start", "key": "RHDHBUGS-3050", "session": "ses_..."}
        {"event": "skill.end", "skill": "rhdh-context", "session": "ses_..."}
    """
    ledger: Dict[str, Any] = {"bug_sessions": defaultdict(list), "skill_ends": defaultdict(list)}
    path = run_root.joinpath(*AUDIT_DIR, METRICS_DIRNAME, LEDGER_NAME)
    if not path.is_file():
        return ledger
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("event") == "bug.start" and event.get("key") and event.get("session"):
            ledger["bug_sessions"][event["key"]].append(event["session"])
        elif event.get("event") == "skill.end" and event.get("skill") and event.get("session"):
            ledger["skill_ends"][event["skill"]].append(event["session"])
    return ledger


def read_packets(run_root: Path) -> Dict[str, Any]:
    path = run_root.joinpath(*AUDIT_DIR, "packets.json")
    if not path.is_file():
        return {}
    try:
        document = json.loads(path.read_text())
    except json.JSONDecodeError as error:
        raise MetricsError(f"packets.json is not valid JSON: {error}") from error
    packets = {}
    for packet in document.get("packets", []):
        if isinstance(packet, dict) and packet.get("key"):
            packets[packet["key"]] = packet
    document["_packets"] = packets
    return document


REVISION_OVERRIDE_VAR = "RHDH_BUG_TRIAGE_SKILL_REVISION"


def skill_revision() -> Optional[str]:
    """Read the checkout's HEAD commit from its ``.git`` files directly.

    Deliberately subprocess-free: the harvest never spawns processes, so a
    repository checkout is inspected, not executed against. The search
    walks up from this file to the filesystem root, so it finds the
    repository even when the skill directory is nested several levels
    deep. An explicit revision in ``RHDH_BUG_TRIAGE_SKILL_REVISION``
    wins over the filesystem when the skill runs from an installed copy
    with no ``.git`` beside it; a malformed override is an error rather
    than a silent ``None``.
    """
    override = os.environ.get(REVISION_OVERRIDE_VAR, "").strip()
    if override:
        if not re.fullmatch(r"[0-9a-f]{40}", override):
            raise MetricsError(f"{REVISION_OVERRIDE_VAR} must be a 40-character commit sha")
        return override
    for directory in Path(__file__).resolve().parents:
        git_path = directory / ".git"
        try:
            if git_path.is_dir():
                git_dir = git_path
            elif git_path.is_file():
                pointer = git_path.read_text().strip()
                if not pointer.startswith("gitdir:"):
                    continue
                git_dir = Path(pointer.split(":", 1)[1].strip())
                if not git_dir.is_absolute():
                    git_dir = directory / git_dir
            else:
                continue
            head = (git_dir / "HEAD").read_text().strip()
            if head.startswith("ref: "):
                head = (git_dir / head[5:].strip()).read_text().strip()
        except OSError:
            return None
        if re.fullmatch(r"[0-9a-f]{40}", head):
            return head
    return None


def _read_chai_metrics(run_root: Path, key: str) -> Optional[Dict[str, Any]]:
    """Read Chai sidecar metrics if present.

    Chai (or any non-OpenCode harness) may write a per-bug sidecar with
    timing/token/skill measurements it can capture. Supported locations:

    - ``01-triage/audit/metrics/<KEY>.chai.json`` — per-key file; both a
      keyed entry (``{KEY: {...}}``) and a direct blob are accepted.
    - ``01-triage/audit/metrics/chai.json`` — shared file; only a keyed
      entry (``{KEY: {...}}``) is accepted to prevent cross-issue
      application of an unkeyed single-bug blob in a batch.
    - ``01-triage/audit/chai.json`` — same keyed-only rule.

    Expected shape is a flat JSON with any of:
    ``wallMs``, ``investigationMs``, ``investigationElapsedSeconds``,
    ``turns``, ``tokens`` (``{input, output, cacheRead, cacheWrite}``),
    ``toolCalls`` (``{count, failed}``), ``skills`` (sanitized skills map),
    or ``timing`` (``{wallMs, idleMs, modelMs, toolMs, toolQueueMs}``).
    Missing fields are ignored. Invalid JSON is ignored.
    """
    # Per-key file: accept both keyed entry and direct metrics blob.
    per_key = run_root.joinpath(*AUDIT_DIR, METRICS_DIRNAME, f"{key}.chai.json")
    if per_key.is_file():
        try:
            data = json.loads(per_key.read_text())
        except (json.JSONDecodeError, OSError):
            data = None
        if isinstance(data, dict):
            if key in data and isinstance(data[key], dict):
                return data[key]
            return data

    # Shared files: only keyed lookup to prevent cross-issue application
    # of an unkeyed blob when multiple bugs share the same batch.
    for path in (
        run_root.joinpath(*AUDIT_DIR, METRICS_DIRNAME, "chai.json"),
        run_root.joinpath(*AUDIT_DIR, "chai.json"),
    ):
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        if isinstance(data, dict) and key in data and isinstance(data[key], dict):
            return data[key]
    return None


def _project_chai_skills(chai: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Project sidecar skills to schemaVersion 5 shape.

    Each skill entry is projected to the documented structure:
    aggregate counts (turns, calls, turnMs), attribution fields
    (role, invocations, attribution), and optionally work or targets
    with aggregate counts only. Raw call arrays and unknown fields
    are stripped so the receipt never carries private per-call data
    from an external sidecar.
    """
    if not chai or not isinstance(chai.get("skills"), dict):
        return {}
    projected: Dict[str, Any] = {}
    for name, skill in chai["skills"].items():
        if not isinstance(name, str) or not isinstance(skill, dict):
            continue
        entry: Dict[str, Any] = {}
        for f in ("role", "attribution"):
            if isinstance(skill.get(f), str):
                entry[f] = skill[f]
        for f in ("invocations", "turns", "calls", "turnMs"):
            if isinstance(skill.get(f), int):
                entry[f] = skill[f]
        if isinstance(skill.get("work"), dict):
            work: Dict[str, Any] = {}
            for wn, wb in skill["work"].items():
                if isinstance(wn, str) and isinstance(wb, dict):
                    we = {
                        f: wb[f] for f in ("turns", "calls", "turnMs") if isinstance(wb.get(f), int)
                    }
                    if we:
                        work[wn] = we
            if work:
                entry["work"] = work
        if isinstance(skill.get("targets"), dict):
            targets: Dict[str, Any] = {}
            for tn, tv in skill["targets"].items():
                if isinstance(tn, str) and isinstance(tv, dict):
                    te = {
                        f: tv[f]
                        for f in ("calls", "totalMs", "turnMs")
                        if isinstance(tv.get(f), int)
                    }
                    if te:
                        targets[tn] = te
            if targets:
                entry["targets"] = targets
        projected[name] = entry
    return projected


def _attachment_name(key: str, packet: Optional[Dict[str, Any]]) -> str:
    plan = (packet or {}).get("commentPlan") or {}
    named = plan.get("metricsFile")
    if named and not is_metrics_receipt_name(key, named):
        raise MetricsError(f"invalid receipt filename for {key}")
    if named:
        return named
    return f"{key}-triage-metrics.json"


def _empty_bucket() -> Dict[str, Any]:
    return {
        "turns": 0,
        "calls": 0,
        "turnMs": 0,
        "targets": defaultdict(lambda: {"totalMs": 0, "turnMs": 0, "calls": []}),
    }


def build_receipt(
    key: str,
    store: Optional[OpenCodeStore],
    ledger: Dict[str, Any],
    packet: Optional[Dict[str, Any]],
    run_root: Path,
) -> Dict[str, Any]:
    ledger_sessions = list(ledger["bug_sessions"].get(key, []))
    sessions = (
        (list(dict.fromkeys(ledger_sessions)) or store.session_ids_for_key(key)) if store else []
    )
    record_source = "ledger" if ledger_sessions else "heuristic-title-match"

    loaded: List[SessionMetrics] = []
    for session_id in sessions:
        loaded.append(store.load(session_id))

    if not any(item.turns or item.calls for item in loaded):
        if not packet:
            raise MetricsError(f"no timing records or triage packet for {key}")
        record_source = "packets-only"

    calls: List[CallRecord] = []
    for session_metrics in loaded:
        calls.extend(session_metrics.calls)
    calls.sort(key=lambda call: call.ran)
    for index, call in enumerate(calls, 1):
        call.i = index

    composed: Dict[str, Dict[str, Any]] = defaultdict(_empty_bucket)
    core: Dict[str, Dict[str, Any]] = defaultdict(_empty_bucket)
    turns_count = 0
    turn_ms_total = 0
    for session_metrics in loaded:
        for turn in session_metrics.turns:
            turns_count += 1
            turn_ms_total += turn["ms"]
            dominant = max(turn["calls"], key=lambda call: call.ms) if turn["calls"] else None
            if dominant is None:
                bucket = core["think-only"]
                bucket["turns"] += 1
                bucket["turnMs"] += turn["ms"]
                continue
            if dominant.skill == CORE_SKILL:
                bucket = core[dominant.work or "other"]
            else:
                bucket = composed[dominant.skill]
            bucket["turns"] += 1
            bucket["turnMs"] += turn["ms"]
            bucket["targets"][dominant.target]["turnMs"] += turn["ms"]
    for call in calls:
        if call.skill == CORE_SKILL:
            bucket = core[call.work or "other"]
        else:
            bucket = composed[call.skill]
        bucket["calls"] += 1
        target = bucket["targets"][call.target]
        target["totalMs"] += call.ms
        target["calls"].append(call.to_dict())

    wall_ms = sum(item.wall_ms for item in loaded)
    turn_ms = sum(item.turn_ms for item in loaded)
    tool_ms = sum(item.tool_ms for item in loaded)
    queue_ms = sum(item.queue_ms for item in loaded)
    model_ms = max(0, turn_ms - tool_ms - queue_ms)
    idle_ms = max(0, wall_ms - turn_ms)
    tokens: Dict[str, int] = defaultdict(int)
    for item in loaded:
        for name, value in item.tokens.items():
            tokens[name] += value

    invoked = [{"skill": call.target, "i": call.i} for call in calls if call.op == "skill-invoke"]

    skills_block: Dict[str, Any] = {}
    core_calls = sum(bucket["calls"] for bucket in core.values())
    core_turns = sum(bucket["turns"] for bucket in core.values())
    core_ms = sum(bucket["turnMs"] for bucket in core.values())
    skills_block[CORE_SKILL] = {
        "role": "core skill of this investigation",
        "invocations": 0,
        "turns": core_turns,
        "calls": core_calls,
        "turnMs": core_ms,
        "work": {
            name: {
                "turns": bucket["turns"],
                "calls": bucket["calls"],
                "turnMs": bucket["turnMs"],
                "targets": {
                    target: dict(values)
                    for target, values in sorted(
                        bucket["targets"].items(), key=lambda item: -item[1]["turnMs"]
                    )
                },
            }
            for name, bucket in sorted(core.items(), key=lambda item: -item[1]["turnMs"])
            if bucket["turns"] > 0 or bucket["calls"] > 0
        },
    }
    attribution_notes = {
        "rhdh-forge": "inferred — adapter signature (gh api); no formal invocation recorded",
        "rhdh-jira-api": "inferred — Jira reads; see work targets for the adapter used",
        "rhdh-context": "inferred — release-record and version-tag verification",
    }
    for skill_name, bucket in sorted(composed.items(), key=lambda item: -item[1]["turnMs"]):
        skills_block[skill_name] = {
            "role": PRESCRIBED_COMPOSITION.get(skill_name, "composed during investigation"),
            "invocations": sum(1 for entry in invoked if entry["skill"] == skill_name),
            "attribution": attribution_notes.get(
                skill_name, "inferred — work signature; no formal invocation recorded"
            ),
            "turns": bucket["turns"],
            "calls": bucket["calls"],
            "turnMs": bucket["turnMs"],
            "targets": {
                target: dict(values)
                for target, values in sorted(
                    bucket["targets"].items(), key=lambda item: -item[1]["turnMs"]
                )
            },
        }

    seen = set(skills_block) | {entry["skill"] for entry in invoked}
    expected_but_not_seen = {
        name: note for name, note in PRESCRIBED_COMPOSITION.items() if name not in seen
    }

    validation = (packet or {}).get("validation") or {}
    verification_block = (packet or {}).get("verification") or {}
    method = str(validation.get("method") or "")
    receipt = {
        "schemaVersion": METRICS_SCHEMA_VERSION,
        "issueKey": key,
        "batchId": run_root.name,
        "skillRevision": skill_revision(),
        "mode": None,
        "recordSource": record_source,
        "generatedAt": now_iso(),
        "sessions": sessions,
        "timing": {
            "wallMs": wall_ms,
            "idleMs": idle_ms,
            "modelMs": model_ms,
            "toolMs": tool_ms,
            "toolQueueMs": queue_ms,
        },
        "turns": {"count": turns_count},
        "tokens": dict(tokens),
        "skills": skills_block,
        "expectedButNotSeen": expected_but_not_seen,
        "verification": {
            "runtimeRequired": True if method == "runtime" else (False if method else None),
            "affectedPathReached": verification_block.get("affectedPathReached"),
            "stopCode": verification_block.get("stopCode"),
        },
        "verdict": (packet or {}).get("verdict"),
        "estimate": {
            "storyPoints": (packet or {}).get("storyPoints"),
            "storyPointsSuggestion": (packet or {}).get("storyPointsSuggestion") or None,
            "confidence": (packet or {}).get("confidence"),
            "confidenceBasis": (packet or {}).get("confidenceBasis") or [],
        },
        "attachmentName": _attachment_name(key, packet),
    }
    if record_source == "packets-only":
        # Enrich packets-only receipts with whatever Chai (or any harness)
        # measured, without inventing values. Explicit schema projection:
        # only documented schemaVersion 5 fields are emitted; the raw
        # sidecar is never passed through.
        chai = _read_chai_metrics(run_root, key)

        # --- timing: full decomposition when the sidecar provides it ---
        chai_timing = None
        if chai:
            timing_src = chai.get("timing") if isinstance(chai.get("timing"), dict) else {}
            wall_ms_chai: Optional[int] = None
            for src in (chai, timing_src):
                for cand in ("wallMs", "investigationMs", "investigationElapsedMs"):
                    if isinstance(src.get(cand), (int, float)):
                        wall_ms_chai = int(src[cand])
                        break
                if wall_ms_chai is not None:
                    break
            if wall_ms_chai is None:
                for src in (chai, timing_src):
                    if isinstance(src.get("investigationElapsedSeconds"), (int, float)):
                        wall_ms_chai = int(src["investigationElapsedSeconds"] * 1000)
                        break

            if wall_ms_chai is not None:

                def _int_or_none(src: dict, name: str) -> Optional[int]:
                    v = src.get(name)
                    return int(v) if isinstance(v, (int, float)) else None

                idle = _int_or_none(timing_src, "idleMs")
                model = _int_or_none(timing_src, "modelMs")
                tool = _int_or_none(timing_src, "toolMs")
                queue = _int_or_none(timing_src, "toolQueueMs")
                # Reconciliation: a complete split must sum to wallMs.
                parts = (idle, model, tool, queue)
                if all(c is not None for c in parts):
                    reconstructed = idle + model + tool + queue
                    if abs(reconstructed - wall_ms_chai) > 100:
                        raise MetricsError(
                            f"sidecar timing does not reconcile: "
                            f"{reconstructed} != wallMs {wall_ms_chai}"
                        )
                chai_timing = {
                    "wallMs": wall_ms_chai,
                    "idleMs": idle,
                    "modelMs": model,
                    "toolMs": tool,
                    "toolQueueMs": queue,
                    "investigationMs": wall_ms_chai,
                }

        # --- tokens: projected to the four valid counter keys ---
        chai_tokens = None
        if chai and isinstance(chai.get("tokens"), dict):
            chai_tokens = {
                k: v
                for k, v in chai["tokens"].items()
                if k in _VALID_TOKEN_KEYS and isinstance(v, int)
            } or None
        # --- turns ---
        chai_turns = None
        if (
            chai
            and isinstance(chai.get("turns"), dict)
            and isinstance(chai["turns"].get("count"), int)
        ):
            chai_turns = {"count": chai["turns"]["count"]}
        elif chai and isinstance(chai.get("turns"), int):
            chai_turns = {"count": chai["turns"]}
        # --- tool calls ---
        chai_tool_calls = None
        if chai and isinstance(chai.get("toolCalls"), dict):
            chai_tool_calls = {
                k: v
                for k, v in chai["toolCalls"].items()
                if k in ("count", "failed") and isinstance(v, int)
            } or None
        # --- skills: projected to schema shape (no raw call arrays) ---
        chai_skills = _project_chai_skills(chai)
        receipt.update(
            timing=chai_timing,
            turns=chai_turns,
            tokens=chai_tokens,
            toolCalls=chai_tool_calls,
            skills=chai_skills if chai_skills else receipt["skills"],
            expectedButNotSeen=dict(chai["expectedButNotSeen"])
            if chai and isinstance(chai.get("expectedButNotSeen"), dict)
            else receipt["expectedButNotSeen"],
            coverage=chai["coverage"]
            if chai and isinstance(chai.get("coverage"), str) and chai["coverage"]
            else None,
            model=chai["model"]
            if chai and isinstance(chai.get("model"), str) and chai["model"]
            else None,
        )
        # Timing invariants are enforced inline when all components
        # are present; partial harness data skips the check.
        return receipt
    check_invariants(receipt, calls)
    return receipt


def check_invariants(receipt: Dict[str, Any], calls: List[CallRecord]) -> None:
    """Fail before writing a receipt whose levels disagree."""
    timing = receipt["timing"]
    reconstructed = timing["idleMs"] + timing["modelMs"] + timing["toolMs"] + timing["toolQueueMs"]
    if abs(reconstructed - timing["wallMs"]) > 100:
        raise MetricsError(
            f"timing decomposition does not sum to wallMs: {reconstructed} != {timing['wallMs']}"
        )
    turns_total = sum(skill["turns"] for skill in receipt["skills"].values())
    if turns_total != receipt["turns"]["count"]:
        raise MetricsError(
            f"skill turns {turns_total} != recorded turns {receipt['turns']['count']}"
        )
    filed = 0
    for skill in receipt["skills"].values():
        if "work" in skill:
            skill_calls = 0
            for bucket in skill["work"].values():
                skill_calls += bucket["calls"]
            if skill_calls != skill["calls"]:
                raise MetricsError(f"core work calls {skill_calls} != skill calls {skill['calls']}")
            filed += skill_calls
        else:
            target_calls = sum(len(target["calls"]) for target in skill["targets"].values())
            if target_calls != skill["calls"]:
                raise MetricsError(
                    f"{skill.get('role')}: target calls {target_calls} != skill calls {skill['calls']}"
                )
            filed += target_calls
    if filed != len(calls):
        raise MetricsError(f"filed {filed} calls but recorded {len(calls)}")


def _public_target(name: str) -> bool:
    return any(pattern.match(name) for pattern in PUBLIC_TARGET_RES) or name in {
        "own-docs",
        "jira-unspecified",
        "skill-invocation",
    }


def sanitize_receipt(receipt: Dict[str, Any]) -> Dict[str, Any]:
    """Strip everything a Jira attachment must not carry.

    Local paths, session IDs, raw command text and private targets are
    removed; aggregates, public repository names and the scoring block stay.
    """
    if receipt["recordSource"] == "packets-only":
        # Explicit schema projection: only documented schemaVersion 5 fields.
        # No raw sidecar blob; unmeasured breakdown stays null.
        base: Dict[str, Any] = {
            "schemaVersion": receipt["schemaVersion"],
            "issueKey": receipt["issueKey"],
            "batchId": receipt["batchId"],
            "skillRevision": receipt["skillRevision"],
            "generatedAt": receipt["generatedAt"],
            "verdict": receipt["verdict"],
            "verification": dict(receipt["verification"]),
            "estimate": dict(receipt["estimate"]),
            "recordSource": "packets-only",
            "attachmentName": receipt.get("attachmentName"),
        }
        # Timing: full breakdown when sidecar provides it, else null
        timing = receipt.get("timing")
        if isinstance(timing, dict) and timing.get("wallMs") is not None:
            base["timing"] = dict(timing)
            base["investigationMs"] = timing.get("investigationMs") or timing.get("wallMs")
        else:
            base["timing"] = None
            base["investigationMs"] = None
        base["turns"] = receipt.get("turns")
        base["toolCalls"] = receipt.get("toolCalls")
        base["tokens"] = receipt.get("tokens")
        # Skills carry real numbers only when something was measured. With
        # no sidecar the packet path holds default zero counters for the
        # core skill, which reads like "the investigation never ran" — a
        # receipt must not assert measurements it does not have, so the
        # block is omitted entirely instead of zero-filled. The full
        # receipt under 01-triage/audit/metrics/<KEY>.json keeps it.
        measured = any(
            base.get(field) is not None for field in ("timing", "turns", "toolCalls", "tokens")
        )
        # Skills: same public-target filtering as session-backed receipts
        raw_skills = receipt.get("skills")
        if measured and raw_skills and isinstance(raw_skills, dict):
            sanitized_skills: Dict[str, Any] = {}
            for sk_name, sk_data in raw_skills.items():
                if not isinstance(sk_data, dict):
                    continue
                entry: Dict[str, Any] = {}
                for f in ("role", "attribution"):
                    if f in sk_data and isinstance(sk_data[f], str):
                        entry[f] = sk_data[f]
                for f in ("invocations", "turns", "calls", "turnMs"):
                    if f in sk_data:
                        entry[f] = sk_data[f]
                if "work" in sk_data and isinstance(sk_data["work"], dict):
                    entry["work"] = {
                        wn: {wf: wb[wf] for wf in ("turns", "calls", "turnMs") if wf in wb}
                        for wn, wb in sk_data["work"].items()
                        if isinstance(wb, dict)
                    }
                elif "targets" in sk_data and isinstance(sk_data["targets"], dict):
                    entry["targets"] = {
                        tn: {
                            tf: tv[tf]
                            for tf in ("calls", "totalMs", "turnMs")
                            if tf in tv and isinstance(tv[tf], int)
                        }
                        for tn, tv in sk_data["targets"].items()
                        if isinstance(tv, dict) and _public_target(tn)
                    }
                sanitized_skills[sk_name] = entry
            base["skills"] = sanitized_skills
        # Safe enrichment fields (no raw sidecar blob). expectedButNotSeen
        # stays in the local full receipt only: on a Jira attachment its
        # "prescribed but unattributed" reading degenerates into a
        # skipped-checks list whenever nothing was measured.
        for field in ("coverage", "model"):
            if receipt.get(field) not in (None, {}, []):
                base[field] = receipt[field]
        return base
    sanitized = {
        "schemaVersion": receipt["schemaVersion"],
        "issueKey": receipt["issueKey"],
        "batchId": receipt["batchId"],
        "skillRevision": receipt["skillRevision"],
        "generatedAt": receipt["generatedAt"],
        "timing": dict(receipt["timing"]),
        "turns": dict(receipt["turns"]),
        "tokens": dict(receipt["tokens"]),
        "verification": dict(receipt["verification"]),
        "verdict": receipt["verdict"],
        "estimate": dict(receipt["estimate"]),
        "skills": {},
    }
    for name, skill in receipt["skills"].items():
        entry = {
            "role": skill["role"],
            "invocations": skill["invocations"],
            "turns": skill["turns"],
            "calls": skill["calls"],
            "turnMs": skill["turnMs"],
        }
        if "attribution" in skill:
            entry["attribution"] = skill["attribution"]
        if "work" in skill:
            entry["work"] = {
                work: {
                    "turns": bucket["turns"],
                    "calls": bucket["calls"],
                    "turnMs": bucket["turnMs"],
                }
                for work, bucket in skill["work"].items()
            }
        else:
            entry["targets"] = {
                target: {
                    "calls": len(values["calls"]),
                    "totalMs": values["totalMs"],
                    "turnMs": values["turnMs"],
                }
                for target, values in skill["targets"].items()
                if _public_target(target)
            }
        sanitized["skills"][name] = entry
    return sanitized


def build_rollup(
    results: List[Dict[str, Any]], receipts: List[Dict[str, Any]], run_root: Path
) -> Dict[str, Any]:
    skills: Dict[str, Dict[str, int]] = defaultdict(lambda: {"turns": 0, "calls": 0, "turnMs": 0})
    targets: Dict[str, Dict[str, int]] = defaultdict(lambda: {"turns": 0, "turnMs": 0})
    expected: Dict[str, int] = defaultdict(int)
    slow_calls: List[Dict[str, Any]] = []
    totals = defaultdict(int)
    runtime_required = 0
    runtime_reached = 0
    for receipt in receipts:
        verification = receipt["verification"]
        if verification.get("runtimeRequired") is True:
            runtime_required += 1
            if verification.get("affectedPathReached") is True:
                runtime_reached += 1
        if receipt["recordSource"] == "packets-only":
            continue
        for name, skill in receipt["skills"].items():
            skills[name]["turns"] += skill["turns"]
            skills[name]["calls"] += skill["calls"]
            skills[name]["turnMs"] += skill["turnMs"]
            source = skill.get("targets") or {}
            for target, values in source.items():
                targets[f"{name}:{target}"]["turns"] += 0
                targets[f"{name}:{target}"]["turnMs"] += values["turnMs"]
        for name in receipt["expectedButNotSeen"]:
            expected[name] += 1
        for skill in receipt["skills"].values():
            buckets = skill.get("targets") or {}
            for values in buckets.values():
                for call in values["calls"]:
                    if call["ms"] > SLOW_CALL_MS:
                        slow_calls.append(
                            {
                                "issueKey": receipt["issueKey"],
                                "tool": call["tool"],
                                "ms": call["ms"],
                                "what": call["what"],
                            }
                        )
        totals["wallMs"] += receipt["timing"]["wallMs"]
        totals["modelMs"] += receipt["timing"]["modelMs"]
        totals["toolMs"] += receipt["timing"]["toolMs"]
        totals["idleMs"] += receipt["timing"]["idleMs"]
        totals["toolQueueMs"] += receipt["timing"]["toolQueueMs"]
        totals["turns"] += receipt["turns"]["count"]
        for name, value in receipt["tokens"].items():
            totals[f"tokens{name.capitalize()}"] += value
    slow_calls.sort(key=lambda call: -call["ms"])
    return {
        "schemaVersion": ROLLUP_SCHEMA_VERSION,
        "generatedAt": now_iso(),
        "batchId": run_root.name,
        "skillRevision": skill_revision(),
        "bugs": len(results),
        "totals": dict(totals),
        "verification": {
            "runtimeRequired": runtime_required,
            "affectedPathReached": runtime_reached,
            "affectedPathReachRate": (
                round(runtime_reached / runtime_required, 3) if runtime_required else None
            ),
        },
        "leaderboards": {
            "skills": [
                dict(entry, skill=name)
                for name, entry in sorted(skills.items(), key=lambda item: -item[1]["turnMs"])
            ],
            "targets": [
                {"target": name, "turnMs": entry["turnMs"]}
                for name, entry in sorted(targets.items(), key=lambda item: -item[1]["turnMs"])[:15]
            ],
            "slowCalls": slow_calls[:20],
        },
        "expectedButNotSeen": dict(expected),
        "errors": [result for result in results if result.get("error")],
    }


def default_store_path() -> str:
    return os.environ.get("OPENCODE_DB") or str(
        Path.home() / ".local" / "share" / "opencode" / "opencode.db"
    )


def _normalize_site(site: str) -> str:
    site = site.strip().rstrip("/")
    if not site:
        raise MetricsError("a Jira site is required to attach receipts")
    if not site.startswith(("http://", "https://")):
        site = "https://" + site
    return site


def _multipart(filename: str, content: bytes, boundary: str) -> bytes:
    header = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: application/json\r\n\r\n"
    ).encode()
    return header + content + f"\r\n--{boundary}--\r\n".encode()


# Receipt fields that change between harvests of the same investigation.
# Every other field — verdict, estimate, verification, timing, turns,
# tokens, skills — must match for an existing attachment to count as this
# run's receipt; these two are harvest bookkeeping, not measurements.
_VOLATILE_RECEIPT_FIELDS = ("batchId", "generatedAt")


def _receipts_equivalent(local: bytes, remote: bytes) -> bool:
    """True when two sanitized receipts carry the same content.

    ``batchId`` and ``generatedAt`` differ between harvests of the same
    run, so they are ignored. Unparsable content is never equivalent: a
    receipt that cannot be read cannot be verified.
    """
    try:
        mine = json.loads(local)
        theirs = json.loads(remote)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return False
    if not isinstance(mine, dict) or not isinstance(theirs, dict):
        return False
    for name in _VOLATILE_RECEIPT_FIELDS:
        mine.pop(name, None)
        theirs.pop(name, None)
    return mine == theirs


def _record_delivery(root: Path, entry: Dict[str, Any]) -> None:
    path = root.joinpath(*AUDIT_DIR, "delivery.json")
    document: Dict[str, Any] = {"schemaVersion": 1, "writes": [], "attachments": []}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text())
            if isinstance(loaded, dict):
                document = loaded
        except json.JSONDecodeError:
            pass
    attachments = document.setdefault("attachments", [])
    # One entry per (key, file), and the latest verification wins: a
    # receipt that stops matching this run's harvest must not stay marked
    # verified from a previous delivery.
    attachments[:] = [
        item
        for item in attachments
        if not (item.get("key") == entry["key"] and item.get("file") == entry["file"])
    ]
    attachments.append(entry)
    document.setdefault("writes", [])
    document.setdefault("schemaVersion", 1)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2) + "\n")


def attach_receipts(
    run_root: str,
    *,
    site: Optional[str] = None,
    email: Optional[str] = None,
    token: Optional[str] = None,
    keys: Optional[List[str]] = None,
    timeout: int = 60,
    opener=None,
) -> List[Dict[str, Any]]:
    """Upload each bug's sanitized metrics receipt and verify it landed.

    This is the delivery-time half of the metrics attachment: the harvester
    wrote the sanitized receipt, and the ``Triage metrics:`` footer pointer
    (see ``ATTACH_METRICS_RECEIPT``) renders in a comment only once a
    verified upload is recorded in ``01-triage/audit/delivery.json`` and
    ``finish`` re-runs, so a draft never names a file the ticket does not
    carry. A bug keeps at most one metrics receipt: when the issue already
    carries one — the stable name or a legacy dated name from an earlier
    delivery — no second file is attached and the result reports
    ``alreadyAttached`` with the existing filename. The existing file is
    read back and compared against this run's harvested receipt before it
    is recorded as verified: a filename match alone does not prove the
    attached content is this run's, so a stale receipt from an earlier
    triage is recorded ``verified: False`` and the footer omits the
    pointer. An attachment that cannot be read back clears any earlier
    verified record the same way — the footer omits the pointer until a
    later run verifies it. Every upload is verified by reading the issue back and
    confirming the filename; each verified write is recorded in
    ``01-triage/audit/delivery.json``. Credentials come from the
    arguments or the ``JIRA_SITE``/``JIRA_EMAIL``/``JIRA_API_TOKEN``
    variables; the harvest itself never reads secrets.
    """
    site = site or os.environ.get("JIRA_SITE", "")
    email = email or os.environ.get("JIRA_EMAIL", "")
    token = token or os.environ.get("JIRA_API_TOKEN", "")
    if not (site and email and token):
        raise MetricsError(
            "attaching receipts needs --site/--email/--token-file or the "
            "JIRA_SITE, JIRA_EMAIL and JIRA_API_TOKEN environment variables"
        )
    if opener is None:
        opener = urllib.request.urlopen
    root = Path(run_root)
    metrics_dir = root.joinpath(*AUDIT_DIR, METRICS_DIRNAME)
    site = _normalize_site(site)
    auth = base64.b64encode(f"{email}:{token}".encode()).decode()

    def request(url: str, *, method: str = "GET", data: bytes = b"", headers: Dict[str, str]):
        req = urllib.request.Request(
            url, data=data if data else None, method=method, headers=headers
        )
        with opener(req, timeout=timeout) as response:
            body = response.read()
            return response.status, body

    results: List[Dict[str, Any]] = []
    for receipt_path in sorted(metrics_dir.glob("*.json")):
        if "-triage-metrics" in receipt_path.name or receipt_path.name in ("ledger.jsonl",):
            continue
        try:
            receipt = json.loads(receipt_path.read_text())
        except json.JSONDecodeError:
            continue
        key = receipt.get("issueKey")
        attachment_name = receipt.get("attachmentName")
        if not key or not attachment_name:
            continue
        if keys and key not in keys:
            continue
        if key != receipt_path.stem or not is_metrics_receipt_name(key, attachment_name):
            results.append({"key": key, "error": "invalid receipt key or attachment filename"})
            continue
        attachment = metrics_dir / attachment_name
        if not attachment.is_file():
            results.append({"key": key, "error": f"sanitized receipt missing: {attachment_name}"})
            continue
        content = attachment.read_bytes()
        boundary = "----rhdh-metrics-" + uuid.uuid4().hex
        try:
            # idempotent delivery: one metrics receipt per bug, ever. Skip
            # when this exact file is attached, and also when an earlier
            # delivery's receipt is: the name used to carry the harvest
            # date, so a bug served before that change holds a different
            # filename for the same receipt.
            status, body = request(
                f"{site}/rest/api/3/issue/{key}?fields=attachment",
                headers={"Authorization": f"Basic {auth}", "Accept": "application/json"},
            )
            entries = json.loads(body).get("fields", {}).get("attachment", [])
            prior = next(
                (
                    item
                    for item in entries
                    if item.get("filename") == attachment_name
                    or is_metrics_receipt_name(key, item.get("filename"))
                ),
                None,
            )
            if prior is not None:
                # A matching filename does not prove the attached content
                # is this run's receipt — an earlier triage under the same
                # (or legacy dated) name leaves a stale file on the
                # ticket. Read the attachment back and compare before the
                # footer may name it; a mismatch stays unverified so the
                # footer omits the pointer.
                prior_name = prior.get("filename")
                verified = False
                note = "attached receipt content not verified"
                if prior.get("id"):
                    try:
                        status, remote = request(
                            f"{site}/rest/api/3/attachment/content/{prior['id']}",
                            headers={
                                "Authorization": f"Basic {auth}",
                                "Accept": "application/json",
                            },
                        )
                    except (urllib.error.HTTPError, OSError) as error:
                        # The attachment is listed but its content cannot
                        # be read, so this run cannot attest it: the
                        # earlier verified record is superseded and the
                        # footer omits the pointer until it verifies again.
                        unreadable = {
                            "key": key,
                            "file": prior_name,
                            "verified": False,
                            "alreadyAttached": True,
                            "note": f"attached receipt unreadable: {error}",
                        }
                        _record_delivery(root, unreadable)
                        results.append(
                            {
                                **unreadable,
                                "error": f"cannot read attached receipt: {error}",
                            }
                        )
                        continue
                    if status == 200 and _receipts_equivalent(content, remote):
                        verified = True
                        note = ""
                    elif status != 200:
                        note = f"attached receipt unreadable (HTTP {status})"
                    else:
                        note = "attached receipt differs from this run's harvested receipt"
                skip = {
                    "key": key,
                    "file": prior_name,
                    "verified": verified,
                    "alreadyAttached": True,
                }
                if note:
                    skip["note"] = note
                if prior_name != attachment_name:
                    skip["requestedName"] = attachment_name
                _record_delivery(root, skip)
                results.append(skip)
                continue
            status, body = request(
                f"{site}/rest/api/3/issue/{key}/attachments",
                method="POST",
                data=_multipart(attachment_name, content, boundary),
                headers={
                    "Authorization": f"Basic {auth}",
                    "X-Atlassian-Token": "no-check",
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                },
            )
            if status not in (200, 201):
                results.append({"key": key, "error": f"upload returned HTTP {status}"})
                continue
            status, body = request(
                f"{site}/rest/api/3/issue/{key}?fields=attachment",
                headers={"Authorization": f"Basic {auth}", "Accept": "application/json"},
            )
            names = [
                item.get("filename")
                for item in json.loads(body).get("fields", {}).get("attachment", [])
            ]
            if attachment_name not in names:
                results.append({"key": key, "error": "attachment not visible on readback"})
                continue
        except urllib.error.HTTPError as error:
            results.append({"key": key, "error": f"upload failed: HTTP {error.code}"})
            continue
        except OSError as error:
            results.append({"key": key, "error": f"upload failed: {error}"})
            continue
        entry = {
            "attachedAt": now_iso(),
            "key": key,
            "file": attachment_name,
            "size": len(content),
            "verified": True,
        }
        _record_delivery(root, entry)
        results.append(entry)
    return results


def record_attachment(run_root: str, pairs: List[str]) -> List[Dict[str, Any]]:
    """Record host-delivered receipt attachments as verified, no credentials.

    The handoff contract lets the host's attachment integration upload the
    sanitized receipt itself. This records that upload the way
    ``attach_receipts`` records its own, so a later ``finish`` can put the
    attached filename in the comment footer instead of the agent editing
    drafts by hand. Each pair is ``KEY=NAME`` where NAME is the filename
    the host reports Jira accepted — hosts may rename the file on upload,
    and the footer must name what a Jira reader can actually see.
    """
    root = Path(run_root)
    metrics_dir = root.joinpath(*AUDIT_DIR, METRICS_DIRNAME)
    recorded: List[Dict[str, Any]] = []
    for pair in pairs:
        if "=" not in pair:
            raise MetricsError(f"record-attachment expects KEY=FILENAME, got {pair!r}")
        key, remote_name = (part.strip() for part in pair.split("=", 1))
        if not key or not remote_name:
            raise MetricsError(f"record-attachment expects KEY=FILENAME, got {pair!r}")
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*-\d+", key):
            raise MetricsError(f"invalid receipt key: {key!r}")
        sanitized_path = metrics_dir / metrics_receipt_name(key)
        if not sanitized_path.is_file():
            raise MetricsError(f"no harvested receipt for {key}")
        canonical = json.loads(sanitized_path.read_text()).get(
            "attachmentName"
        ) or metrics_receipt_name(key)
        delivery_path = root.joinpath(*AUDIT_DIR, "delivery.json")
        delivery: Dict[str, Any] = {}
        if delivery_path.is_file():
            try:
                loaded = json.loads(delivery_path.read_text())
                if isinstance(loaded, dict):
                    delivery = loaded
            except json.JSONDecodeError:
                pass
        delivery["attachments"] = [
            item
            for item in delivery.get("attachments", [])
            if item.get("key") != key or item.get("file") != canonical
        ]
        entry = {
            "attachedAt": now_iso(),
            "key": key,
            "file": canonical,
            "remoteName": remote_name,
            "verified": True,
        }
        delivery["attachments"].append(entry)
        delivery.setdefault("writes", [])
        delivery.setdefault("schemaVersion", 1)
        delivery_path.parent.mkdir(parents=True, exist_ok=True)
        delivery_path.write_text(json.dumps(delivery, indent=2) + "\n")
        recorded.append(entry)
    return recorded


def harvest_run(run_root: str, db_path: str = "", *, packets_only: bool = False) -> Dict[str, Any]:
    """Harvest every bug in a run; a per-bug failure never stops the batch."""
    root = Path(run_root)
    if not root.is_dir():
        raise MetricsError(f"run root not found: {root}")
    path = db_path or default_store_path()
    store = OpenCodeStore(path) if not packets_only and Path(path).is_file() else None
    ledger = read_ledger(root)
    packets_doc = read_packets(root)
    packets = packets_doc.get("_packets", {})

    metrics_dir = root.joinpath(*AUDIT_DIR, METRICS_DIRNAME)
    metrics_dir.mkdir(parents=True, exist_ok=True)

    keys: List[str] = []
    for key in list(ledger["bug_sessions"]) + list(packets):
        if key not in keys:
            keys.append(key)

    results: List[Dict[str, Any]] = []
    receipts: List[Dict[str, Any]] = []
    for key in keys:
        try:
            try:
                receipt = build_receipt(key, store, ledger, packets.get(key), root)
            except sqlite3.DatabaseError as error:
                if not packets.get(key):
                    raise
                receipt = build_receipt(key, None, ledger, packets[key], root)
                receipt["timingUnavailableReason"] = str(error)
            write_json(metrics_dir / f"{key}.json", receipt)
            write_json(metrics_dir / receipt["attachmentName"], sanitize_receipt(receipt))
            turns = receipt.get("turns")
            results.append(
                {
                    "key": key,
                    "recordSource": receipt["recordSource"],
                    "turns": turns.get("count") if isinstance(turns, dict) else None,
                    "verdict": receipt["verdict"],
                    "attachment": receipt["attachmentName"],
                    "unmeasured": not any(
                        receipt.get(field) is not None
                        for field in ("timing", "turns", "toolCalls", "tokens")
                    ),
                }
            )
            receipts.append(receipt)
        except (MetricsError, sqlite3.Error, KeyError, TypeError, ValueError) as error:
            results.append({"key": key, "error": str(error)})
    rollup = build_rollup(results, receipts, root)
    rollup["unmeasured"] = [
        entry["key"] for entry in results if entry.get("unmeasured") and entry.get("key")
    ]
    write_json(root.joinpath(*AUDIT_DIR, "metrics.json"), rollup)
    return rollup
