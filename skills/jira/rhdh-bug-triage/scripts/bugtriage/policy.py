"""Draft evidence-bounded triage findings, with separate advisory close gates.

Structural gates cannot establish the truth of a citation. Independent reviewers
must read the artifacts; a score or an assessment boolean is never that proof.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import parse_qs, urlsplit

from .duplicates import DUPLICATE_CLOSE_THRESHOLD, DuplicateCandidate
from .model import JIRA_KEY_RE, PRIORITY_LEVELS, Ticket, parse_datetime

POLICY_VERSION = 6
FIXED_CLOSE_THRESHOLD = 0.80
VERDICTS = {
    "duplicate",
    "already_fixed",
    "still_valid",
    "no_longer_valid",
    "needs_repro",
    "unclear",
}
CLOSE_ACTIONS = {"propose_close_duplicate", "propose_close_fixed"}
EVIDENCE_STRENGTHS = {"direct": 1.0, "strong": 0.8, "supporting": 0.5, "limited": 0.0}
EVIDENCE_TYPES = {"jira", "pr", "commit", "release_note", "code", "doc", "repro", "comment", "ci"}
NEXT_CHECK_METHODS = {"code", "runtime", "documentation", "dependency", "artifact"}
VALIDATION_TYPES = {
    "code": {"code", "pr", "commit"},
    "runtime": {"repro"},
    "documentation": {"doc", "release_note"},
    "dependency": {"code", "doc", "pr", "commit", "release_note"},
}
# Read-only remediation guidance attached to every investigated bug. It is a
# plan, not a change and not proof: it names where a fix would land and how.
FIX_PLAN_COMPLEXITIES = {"trivial", "small", "moderate", "large", "none"}
REPRO_RESULTS = {
    "",
    "not_run",
    "unknown",
    "reproduced",
    "not_reproduced",
    "fails",
    "passes",
    "persists",
    "resolved",
}
JIRA_BROWSE_URL = "https://redhat.atlassian.net/browse/"
# Repositories outside the RHDH organization are upstream projects RHDH is built
# on top of. A fix there cannot be opened as a pull request by this workflow; it
# is attached to the RHDHBUGS issue as a patch and picked up once upstream ships.
RHDH_ORGANIZATIONS = {"redhat-developer"}


def is_upstream_repository(repository: str) -> bool:
    """True when the repository is not one of RHDH's own GitHub repositories."""
    return repository.strip().lower().split("/", 1)[0] not in RHDH_ORGANIZATIONS


PROOF_FIELDS = {
    "duplicate": ("sameFailure", "sameTrigger", "sameFix", "canonical"),
    "already_fixed": ("fixMatches", "releaseContains", "validation"),
    "no_longer_valid": ("scopeRemoval",),
}


@dataclass
class Evidence:
    type: str
    ref: str
    why: str
    strength: str = "supporting"

    def to_dict(self) -> Dict[str, str]:
        return dict(type=self.type, ref=self.ref, why=self.why, strength=self.strength)


@dataclass
class Assessment:
    key: str
    verdict: str = ""
    duplicate_of: str = ""
    evidence: List[Evidence] = field(default_factory=list)
    fix_pr: str = ""
    fix_commit: str = ""
    fix_release: str = ""
    fix_released: bool = False
    fix_merged: bool = False
    fix_covers_whole_issue: bool = False
    fix_review_release: str = ""
    fix_contained_in_review: bool = False
    proof: Dict[str, Any] = field(default_factory=dict)
    repro_result: str = ""
    repro_release: str = ""
    notes: str = ""
    # Legacy free-form drafts are accepted as input, never emitted or trusted.
    comment: str = ""
    recommended_step: str = ""
    follow_up: Dict[str, Any] = field(default_factory=dict)
    independent_passes: int = 0
    agreement: bool = False
    invalid_evidence: List[Dict[str, Any]] = field(default_factory=list)
    validation: Dict[str, Any] = field(default_factory=dict)
    history_review: Dict[str, Any] = field(default_factory=dict)
    next_check: Dict[str, Any] = field(default_factory=dict)
    fix_evidence: Dict[str, Any] = field(default_factory=dict)
    comparisons: List[Dict[str, Any]] = field(default_factory=list)
    investigation: Dict[str, Any] = field(default_factory=dict)
    fix_plan: Dict[str, Any] = field(default_factory=dict)
    handoff: Dict[str, Any] = field(default_factory=dict)
    priority_suggestion: Dict[str, Any] = field(default_factory=dict)
    story_points_suggestion: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Packet:
    key: str
    summary: str
    status: str
    verdict: str
    confidence: float
    confidence_basis: List[str]
    action: str
    recommended_step: str
    evidence: List[Evidence]
    duplicate_candidates: List[DuplicateCandidate]
    priority: str = ""
    target: str = ""
    explicit_duplicate_link: bool = False
    gaps: List[str] = field(default_factory=list)
    notes: str = ""
    customer_signals: List[str] = field(default_factory=list)
    current_release: str = ""
    independent_passes: int = 0
    agreement: bool = False
    proposed_comment: str = ""
    verification_errors: List[str] = field(default_factory=list)
    invalid_evidence: List[Dict[str, Any]] = field(default_factory=list)
    policy_version: int = POLICY_VERSION
    comment_plan: Dict[str, Any] = field(default_factory=dict)
    proof: Dict[str, Any] = field(default_factory=dict)
    fix: Dict[str, Any] = field(default_factory=dict)
    validation: Dict[str, Any] = field(default_factory=dict)
    repro: Dict[str, Any] = field(default_factory=dict)
    next_check: Dict[str, Any] = field(default_factory=dict)
    fix_evidence: Dict[str, Any] = field(default_factory=dict)
    discovery: Dict[str, Any] = field(default_factory=dict)
    verification: Dict[str, Any] = field(default_factory=dict)
    comparisons: List[Dict[str, Any]] = field(default_factory=list)
    investigation: Dict[str, Any] = field(default_factory=dict)
    fix_plan: Dict[str, Any] = field(default_factory=dict)
    handoff: Dict[str, Any] = field(default_factory=dict)
    priority_suggestion: Dict[str, Any] = field(default_factory=dict)
    story_points_suggestion: Dict[str, Any] = field(default_factory=dict)
    story_points: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "summary": self.summary,
            "status": self.status,
            "priority": self.priority,
            "prioritySuggestion": self.priority_suggestion,
            "storyPoints": self.story_points,
            "storyPointsSuggestion": self.story_points_suggestion,
            "verdict": self.verdict,
            "confidence": round(self.confidence, 3),
            "confidenceBasis": self.confidence_basis,
            "action": self.action,
            "recommendedStep": self.recommended_step,
            "target": self.target,
            "explicitDuplicateLink": self.explicit_duplicate_link,
            "evidence": [item.to_dict() for item in self.evidence],
            "duplicateCandidates": [item.to_dict() for item in self.duplicate_candidates],
            "gaps": self.gaps,
            "notes": self.notes,
            "customerSignals": self.customer_signals,
            "currentRelease": self.current_release,
            "review": {"independentPasses": self.independent_passes, "agree": self.agreement},
            "proposedComment": self.proposed_comment,
            "verificationErrors": self.verification_errors,
            "invalidEvidence": self.invalid_evidence,
            "policyVersion": self.policy_version,
            "commentPlan": self.comment_plan,
            "proof": self.proof,
            "fix": self.fix,
            "validation": self.validation,
            "repro": self.repro,
            "nextCheck": self.next_check,
            "fixEvidence": self.fix_evidence,
            "discovery": self.discovery,
            "verification": self.verification,
            "comparisons": self.comparisons,
            "investigation": self.investigation,
            "fixPlan": self.fix_plan,
            "handoff": self.handoff,
            "investigationOutcome": investigation_outcome(self),
            "sameRecord": bool(
                any(c.get("relationship") == "same_record" for c in self.comparisons)
                or self.target
                and (
                    self.target == self.key
                    or any(
                        c.key == self.target and c.same_record for c in self.duplicate_candidates
                    )
                )
            ),
        }


def valid_ref(ref: str) -> bool:
    if JIRA_KEY_RE.fullmatch(ref):
        return True
    try:
        url = urlsplit(ref)
        return bool(
            url.scheme == "https"
            and url.hostname
            and not url.username
            and not url.password
            and not re.search(r"[\s<>\[\]()]", ref)
        )
    except ValueError:
        return False


def _evidence_from(item: Any) -> Optional[Evidence]:
    if not isinstance(item, dict):
        return None
    kind = str(item.get("type") or "").strip().lower()
    ref = str(item.get("ref") or "").strip()
    why = str(item.get("why") or "").strip()
    strength = str(item.get("strength") or "supporting").strip().lower()
    if (
        kind not in EVIDENCE_TYPES
        or not valid_ref(ref)
        or not why
        or strength not in EVIDENCE_STRENGTHS
    ):
        return None
    return Evidence(kind, ref, why, strength)


def load_assessment(path: str) -> Assessment:
    with open(path, encoding="utf-8") as handle:
        return parse_assessment(json.load(handle))


def parse_assessment(document: Dict[str, Any]) -> Assessment:
    if not isinstance(document, dict):
        raise ValueError("assessment must be an object")
    key = str(document.get("key") or "").strip()
    if not JIRA_KEY_RE.fullmatch(key):
        raise ValueError("assessment has no valid issue key")
    verdict = str(document.get("verdict") or "").strip().lower()
    if verdict and verdict not in VERDICTS:
        raise ValueError(f"unknown verdict {verdict!r}")
    evidence, invalid = [], []
    for item in document.get("evidence") or []:
        parsed = _evidence_from(item)
        if parsed is None:
            invalid.append(item if isinstance(item, dict) else {"value": str(item)})
        else:
            evidence.append(parsed)
    fix = document.get("fix") if isinstance(document.get("fix"), dict) else {}
    if "fixEvidence" in document and not isinstance(document["fixEvidence"], dict):
        raise ValueError("fixEvidence must be an object")
    fix_evidence = document.get("fixEvidence", {})
    comparisons = document.get("comparisons", [])
    if "investigation" in document and not isinstance(document["investigation"], dict):
        raise ValueError("investigation must be an object")
    if not isinstance(comparisons, list) or any(
        not isinstance(value, dict) for value in comparisons
    ):
        raise ValueError("comparisons must be a list of comparison objects")
    if (
        not isinstance(fix_evidence.get("scenario", ""), str)
        or not isinstance(fix_evidence.get("unverified", []), list)
        or any(not isinstance(value, str) for value in fix_evidence.get("unverified", []))
    ):
        raise ValueError(
            "fixEvidence needs a string scenario and a list of unverified requirements"
        )
    repro = document.get("repro") if isinstance(document.get("repro"), dict) else {}
    review = document.get("review") if isinstance(document.get("review"), dict) else {}
    passes = review.get("independentPasses", 0)
    priority_suggestion = document.get("prioritySuggestion")
    if "prioritySuggestion" in document and not isinstance(priority_suggestion, dict):
        raise ValueError("prioritySuggestion must be an object")
    if priority_suggestion:
        level = str(priority_suggestion.get("level") or "").strip()
        reason = str(priority_suggestion.get("reason") or "").strip()
        if level not in PRIORITY_LEVELS:
            raise ValueError(
                "prioritySuggestion.level must be one of " + ", ".join(PRIORITY_LEVELS)
            )
        if not reason:
            raise ValueError("prioritySuggestion needs a reason")
        if priority_suggestion.get("ref") not in {item.ref for item in evidence}:
            raise ValueError("prioritySuggestion needs an assessment evidence ref")
    story_points_suggestion = document.get("storyPointsSuggestion")
    if "storyPointsSuggestion" in document and not isinstance(story_points_suggestion, dict):
        raise ValueError("storyPointsSuggestion must be an object")
    if story_points_suggestion:
        points = story_points_suggestion.get("points")
        if isinstance(points, bool) or not isinstance(points, (int, float)) or points <= 0:
            raise ValueError("storyPointsSuggestion.points must be a positive number")
        if not str(story_points_suggestion.get("reason") or "").strip():
            raise ValueError("storyPointsSuggestion needs a reason")
        if story_points_suggestion.get("ref") not in {item.ref for item in evidence}:
            raise ValueError("storyPointsSuggestion needs an assessment evidence ref")
    classification = document.get("investigation", {}).get("classification")
    if "classification" in document.get("investigation", {}) and (
        not isinstance(classification, dict)
        or classification.get("kind") not in {"bug", "feature", "task", "uncertain"}
        or not isinstance(classification.get("basis"), str)
        or not classification["basis"].strip()
        or classification.get("ref") not in {item.ref for item in evidence}
    ):
        raise ValueError("classification needs a kind, basis and an assessment evidence ref")
    return Assessment(
        key=key,
        verdict=verdict,
        duplicate_of=str(document.get("duplicateOf") or "").strip(),
        evidence=evidence,
        invalid_evidence=invalid,
        fix_pr=str(fix.get("pr") or "").strip(),
        fix_commit=str(fix.get("commit") or "").strip(),
        fix_release=str(fix.get("release") or "").strip(),
        fix_released=fix.get("released") is True,
        fix_merged=fix.get("merged") is True,
        fix_covers_whole_issue=fix.get("coversWholeIssue") is True,
        fix_review_release=str(fix.get("reviewRelease") or "").strip(),
        fix_contained_in_review=fix.get("containedInReviewRelease") is True,
        proof=document.get("proof") if isinstance(document.get("proof"), dict) else {},
        validation=(document["validation"] if isinstance(document.get("validation"), dict) else {}),
        history_review=(
            document["historyReview"] if isinstance(document.get("historyReview"), dict) else {}
        ),
        repro_result=str(repro.get("result") or ""),
        repro_release=str(repro.get("release") or ""),
        notes=str(document.get("notes") or ""),
        comment=str(document.get("comment") or ""),
        recommended_step=str(document.get("recommendedStep") or ""),
        next_check=document.get("nextCheck") if isinstance(document.get("nextCheck"), dict) else {},
        fix_evidence=document.get("fixEvidence")
        if isinstance(document.get("fixEvidence"), dict)
        else {},
        follow_up=document.get("followUp") if isinstance(document.get("followUp"), dict) else {},
        independent_passes=passes if type(passes) is int else 0,
        agreement=review.get("agree") is True,
        comparisons=comparisons,
        investigation=document.get("investigation", {}),
        fix_plan=document.get("fixPlan") if isinstance(document.get("fixPlan"), dict) else {},
        handoff=document.get("handoff") if isinstance(document.get("handoff"), dict) else {},
        priority_suggestion=priority_suggestion or {},
        story_points_suggestion=story_points_suggestion or {},
    )


def evidence_confidence(evidence: Iterable[Evidence]) -> tuple[float, List[str]]:
    items = list(evidence)
    if not items:
        return 0.0, ["no valid evidence"]
    best = max(EVIDENCE_STRENGTHS.get(item.strength, 0.0) for item in items)
    # Two line ranges in the same file are not independent artifacts.
    artifacts = {
        item.ref.split("#", 1)[0] for item in items if item.strength in ("direct", "strong")
    }
    bonus = min(0.08, 0.04 * max(0, len(artifacts) - 1))
    return min(0.98, best + bonus), [
        f"best evidence weight: {best:.2f}",
        "structural citation-strength score, not a probability or factual reliability guarantee",
    ]


def _release_tuple(value: str):
    match = re.fullmatch(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", value.strip())
    return tuple(int(part or 0) for part in match.groups()) if match else None


def _jira_ref(ref: str) -> str:
    if JIRA_KEY_RE.fullmatch(ref):
        return ref
    if ref.startswith(JIRA_BROWSE_URL):
        key = urlsplit(ref).path.rsplit("/", 1)[-1]
        return key if JIRA_KEY_RE.fullmatch(key) else ""
    return ""


def _ref_label(ref: str, url, tail: str) -> str:
    """Human label for a non-Jira link; the shape of the URL picks the noun."""
    if "/pull/" in ref:
        return f"PR #{tail}"
    if "/commit/" in ref:
        return f"commit {tail[:7]}"
    if "/blob/" in url.path:
        return f"{tail}:{url.fragment}" if url.fragment else tail
    focused = parse_qs(url.query).get("focusedCommentId")
    if focused:
        return f"{tail} comment {focused[0]}"
    if "/releases/" in url.path or "/errata/" in url.path:
        return "release record"
    return f"{url.hostname}: {tail}" if tail else str(url.hostname)


def ref_link(ref: str, label: str = "") -> str:
    if not ref:
        return ""
    if JIRA_KEY_RE.fullmatch(ref):
        return f"[{label or ref}]({JIRA_BROWSE_URL}{ref})"
    if ref.startswith("https://"):
        url = urlsplit(ref)
        tail = url.path.rstrip("/").rsplit("/", 1)[-1]
        if not label:
            label = _ref_label(ref, url, tail)
        return f"[{label}]({ref})"
    return f"`{ref}`"


def _proof_errors(packet: Packet) -> List[str]:
    errors = []
    cited = {item.ref: item for item in packet.evidence}
    for name in PROOF_FIELDS.get(packet.verdict, ()):
        claim = packet.proof.get(name)
        if (
            not isinstance(claim, dict)
            or not isinstance(claim.get("summary"), str)
            or not claim["summary"].strip()
        ):
            errors.append(f"proof.{name} needs a clear summary and cited references")
            continue
        refs = claim.get("refs")
        if (
            not isinstance(refs, list)
            or not refs
            or any(not isinstance(ref, str) or ref not in cited for ref in refs)
        ):
            errors.append(f"proof.{name} references missing or uncited evidence")
        elif not any(cited[ref].strength == "direct" for ref in refs):
            errors.append(f"proof.{name} lacks direct evidence")
    return errors


def _claim_evidence(packet: Packet, name: str) -> List[Evidence]:
    claim = packet.proof.get(name)
    refs = claim.get("refs", []) if isinstance(claim, dict) else []
    return [
        item
        for item in packet.evidence
        if isinstance(refs, list) and item.ref in refs and item.strength == "direct"
    ]


def _validation_errors(packet: Packet, result: str = "") -> List[str]:
    """A citation-strength score and historical reproduction are not validation."""
    validation = packet.validation
    if not isinstance(validation, dict) or not validation:
        return ["current-release validation is missing"]
    errors = []
    if _release_tuple(packet.current_release) is None:
        errors.append("validation needs an exact numeric current release")
    if validation.get("release") != packet.current_release:
        errors.append("validation must name the exact current release")
    method = validation.get("method")
    if not isinstance(method, str) or method not in VALIDATION_TYPES:
        errors.append("validation method must be code, runtime, documentation or dependency")
    outcome = validation.get("result")
    if outcome not in ("persists", "resolved", "unknown") or (result and outcome != result):
        errors.append(f"validation result must be {result or 'persists, resolved or unknown'}")
    if not isinstance(validation.get("summary"), str) or not validation["summary"].strip():
        errors.append("validation needs a causal summary")
    refs = validation.get("refs")
    cited = {item.ref: item for item in packet.evidence}
    if (
        not isinstance(refs, list)
        or not refs
        or any(not isinstance(ref, str) or ref not in cited for ref in refs)
    ):
        errors.append("validation references missing or uncited evidence")
    elif any(cited[ref].strength != "direct" for ref in refs):
        errors.append("validation requires direct cited evidence")
    elif isinstance(method, str) and method in VALIDATION_TYPES:
        if not any(cited[ref].type in VALIDATION_TYPES[method] for ref in refs):
            errors.append("validation citations do not support the named method")
    return errors


def input_errors(ticket: Ticket, *, require_customer_coverage: bool = True) -> List[str]:
    """Require screened delivery inputs separately from private behavior evidence."""
    errors = []
    if ticket.status.strip().casefold() in ("", "unknown", "none", "n/a", "unavailable"):
        errors.append("Jira status is unknown; retrieve it before a confident finding")
    if not ticket.description.strip():
        errors.append("Jira description is missing; retrieve the reported failure")
    payload = ticket.raw.get("fields", ticket.raw)
    if not isinstance(payload, dict):
        payload = {}
    if require_customer_coverage and (
        ticket.customer_fields_complete is not True
        or not ticket.customer_fields_read
        or ticket.unmapped_custom_fields
        or not isinstance(payload.get("labels"), list)
        or not isinstance(payload.get("issuelinks"), list)
    ):
        errors.append(
            "customer-field read coverage is incomplete; retrieve mapped fields, labels and links"
        )
    return errors


def _contradiction_errors(packet: Packet, result: str) -> List[str]:
    errors = []
    repro_result = packet.repro.get("result", "")
    current_release = _release_tuple(packet.current_release)
    repro_release = _release_tuple(str(packet.repro.get("release") or ""))
    if not isinstance(repro_result, str) or repro_result not in REPRO_RESULTS:
        errors.append("repro result is not a recognized outcome")
    elif current_release is not None and repro_release == current_release:
        contradicts = (
            repro_result in ("reproduced", "fails", "persists")
            if result == "resolved"
            else repro_result in ("not_reproduced", "passes", "resolved")
        )
        if contradicts:
            errors.append("current-release reproduction contradicts the claimed validation outcome")
    return errors


def _fix_evidence_errors(packet: Packet) -> List[str]:
    """Missing verification is not positive evidence of a working subset."""
    record = packet.fix_evidence
    if not record:
        return []  # Backward-compatible: legacy assessments use existing proof gates.
    state = record.get("state")
    if state not in (
        "not_assessed",
        "not_established",
        "partial_fix_supported",
        "verified_for_stated_scope",
    ):
        return ["fixEvidence.state is unknown"]
    if state in ("not_assessed", "not_established"):
        if state == "not_assessed" and any(
            record.get(name) for name in ("covered", "incorporation", "validation")
        ):
            return ["fixEvidence was assessed; insufficient proof must use not_established"]
        return (
            ["already_fixed conflicts with unverified fixEvidence.state"]
            if packet.verdict == "already_fixed"
            else []
        )
    errors = []
    if not isinstance(record.get("scenario"), str) or not record["scenario"].strip():
        errors.append("fixEvidence needs an explicit scenario boundary")
    cited = {item.ref for item in packet.evidence if item.strength == "direct"}

    def supported(claim):
        return (
            isinstance(claim, dict)
            and isinstance(claim.get("summary"), str)
            and bool(claim["summary"].strip())
            and isinstance(claim.get("refs"), list)
            and bool(claim["refs"])
            and all(isinstance(ref, str) and ref in cited for ref in claim["refs"])
        )

    covered = record.get("covered")
    if (
        not isinstance(covered, list)
        or not covered
        or not all(supported(claim) for claim in covered)
    ):
        errors.append("fixEvidence working subset needs positive, directly cited coverage evidence")
    if state == "partial_fix_supported" and packet.verdict == "already_fixed":
        errors.append("partial fix does not establish whole-issue resolution")
    if state == "verified_for_stated_scope":
        for dimension in ("incorporation", "validation"):
            if not supported(record.get(dimension)):
                errors.append(f"fixEvidence.{dimension} needs direct scoped evidence")
        if record.get("unverified"):
            errors.append("fixEvidence still has unverified requirements in the stated scope")
    return errors


def _comparison_errors(packet: Packet, comparison: dict) -> List[str]:
    key, relationship = comparison.get("key"), comparison.get("relationship")
    if not isinstance(key, str) or not JIRA_KEY_RE.fullmatch(key):
        return ["comparison needs a valid candidate key"]
    if relationship not in (
        "same_record",
        "duplicate_supported",
        "different",
        "related_only",
        "insufficient_evidence",
    ):
        return [f"comparison {key} has unknown relationship"]
    if not isinstance(comparison.get("summary"), str) or not comparison["summary"].strip():
        return [f"comparison {key} needs a causal summary or missing fact"]
    same_record = key == packet.key or any(
        c.key == key and c.same_record for c in packet.duplicate_candidates
    )
    if relationship == "same_record":
        return [] if same_record else [f"comparison {key} has no verified alias/self identity"]
    if relationship == "insufficient_evidence":
        return []
    if same_record:
        return [f"comparison {key} identifies the same record, not another report"]
    refs = comparison.get("refs")
    direct = {
        _jira_ref(item.ref)
        for item in packet.evidence
        if item.type == "jira"
        and item.strength == "direct"
        and isinstance(refs, list)
        and item.ref in refs
    }
    if not {packet.key, key} <= direct:
        return [f"comparison {key} needs direct citations of both reports"]
    return []


def investigation_errors(record: dict, evidence: List[Evidence], release: str) -> List[str]:
    """Require an actual requirement-level investigation, not an unclear label."""
    if not record or record.get("status") not in ("completed", "blocked"):
        return ["investigation is missing or not started"]
    errors = []
    for name in ("scope", "mechanism"):
        if not isinstance(record.get(name), str) or not record[name].strip():
            errors.append(f"investigation.{name} needs the actual inspected scenario/path")
    if record.get("release") != release:
        errors.append("investigation must name the exact reviewed release")
    requirements = record.get("requirements")
    if not isinstance(requirements, list) or not requirements:
        return errors + ["investigation needs reported acceptance requirements and observations"]
    cited = {item.ref: item for item in evidence}
    unknown = False
    methods = {
        **VALIDATION_TYPES,
        "artifact": {"code", "doc", "release_note", "commit"},
        "report": {"jira"},
    }
    for requirement in requirements:
        if not isinstance(requirement, dict):
            errors.append("investigation requirement must be an object")
            continue
        result = requirement.get("result")
        unknown |= result == "unknown"
        if result not in ("satisfied", "violated", "unknown"):
            errors.append("investigation requirement result must be satisfied, violated or unknown")
        for name in ("statement", "observed"):
            if not isinstance(requirement.get(name), str) or not requirement[name].strip():
                errors.append(f"investigation requirement needs {name}")
        method, refs = requirement.get("method"), requirement.get("refs")
        if not isinstance(method, str) or method not in methods:
            errors.append("investigation requirement needs an explicit verification method")
        if (
            not isinstance(refs, list)
            or not refs
            or any(not isinstance(ref, str) or ref not in cited for ref in refs)
        ):
            errors.append("investigation requirement references missing or uncited evidence")
        elif result in ("satisfied", "violated"):
            allowed = methods.get(method, set()) if isinstance(method, str) else set()
            if (
                any(cited[ref].strength != "direct" for ref in refs)
                or method == "report"
                or not any(cited[ref].type in allowed for ref in refs)
            ):
                errors.append(
                    "positive/negative behavior observations need direct method-matching evidence, not report status"
                )
    if record["status"] == "completed" and unknown:
        errors.append("investigation with unverified requirements is blocked, not completed")
    if record["status"] == "blocked" and (
        not unknown or not isinstance(record.get("blocker"), str) or not record["blocker"].strip()
    ):
        errors.append(
            "blocked investigation needs a specific missing check and an unknown requirement"
        )
    return errors


def fix_plan_errors(fix_plan: Dict[str, Any], evidence: List[Evidence], verdict: str) -> List[str]:
    """Require usable read-only remediation guidance for an investigated bug.

    A fix plan names where a correction would land and how; it is guidance for
    the human or the separately authorized fix workflow, never a change, a
    claim that the fix exists, or closure permission. Resolution-only
    verdicts (duplicate, already fixed, obsolete) may use complexity
    ``none`` and describe the resolution action instead of a code change.
    """
    if not isinstance(fix_plan, dict) or not fix_plan:
        return ["fixPlan is missing; every investigated bug needs read-only fix guidance"]
    errors: List[str] = []
    approach = fix_plan.get("approach")
    if not isinstance(approach, str) or not approach.strip():
        errors.append("fixPlan.approach needs the concrete remediation or resolution approach")
    complexity = fix_plan.get("complexity")
    if complexity not in FIX_PLAN_COMPLEXITIES:
        errors.append(
            "fixPlan.complexity must be one of " + ", ".join(sorted(FIX_PLAN_COMPLEXITIES))
        )
    if verdict not in {"duplicate", "already_fixed", "no_longer_valid"} and complexity == "none":
        errors.append(
            "fixPlan.complexity 'none' is only for resolution-only verdicts "
            "(duplicate, already_fixed, no_longer_valid)"
        )
    areas = fix_plan.get("areas", [])
    if not isinstance(areas, list) or any(
        not isinstance(area, dict)
        or not isinstance(area.get("repository"), str)
        or not str(area.get("repository", "")).strip()
        or not isinstance(area.get("paths", []), list)
        or any(not isinstance(path, str) or not path.strip() for path in area.get("paths", []))
        for area in areas
    ):
        errors.append("fixPlan.areas entries need a repository and a list of paths")
    refs = fix_plan.get("refs", [])
    cited = {item.ref for item in evidence}
    if not isinstance(refs, list) or any(
        not isinstance(ref, str) or not valid_ref(ref) for ref in refs
    ):
        errors.append("fixPlan.refs must be valid Jira keys or HTTPS references")
    else:
        missing = [ref for ref in refs if ref not in cited]
        if missing:
            errors.append(
                "fixPlan references evidence the assessment does not cite: " + ", ".join(missing)
            )
    return errors


def investigation_outcome(packet: Packet) -> str:
    """Scope-limited behavior finding, independent of closure/delivery gates."""
    record = packet.investigation
    if not record:
        return "not_recorded"
    if investigation_errors(record, packet.evidence, packet.current_release):
        return "invalid"
    results = [requirement["result"] for requirement in record["requirements"]]
    if "violated" in results:
        return "requirement_violated"
    if "unknown" in results:
        return "not_determined"
    return "requirements_satisfied_in_stated_scope"


def verify_packet(packet: Packet, ticket: Ticket) -> List[str]:
    """Recheck saved findings; this checks structure, not a source's factual truth."""
    if packet.action == "abstain":
        return []
    errors = _fix_evidence_errors(packet)
    if packet.investigation:
        errors.extend(
            investigation_errors(packet.investigation, packet.evidence, packet.current_release)
        )
        requirements = packet.investigation.get("requirements")
        results = (
            {
                r["result"]
                for r in requirements
                if isinstance(r, dict) and isinstance(r.get("result"), str)
            }
            if isinstance(requirements, list)
            else set()
        )
        if packet.verdict == "already_fixed" and results != {"satisfied"}:
            errors.append(
                "whole-fix recommendation contradicts unsatisfied investigation requirements"
            )
        if packet.verdict == "still_valid" and "violated" not in results:
            errors.append("still-valid finding needs a violated investigation requirement")
    for comparison in packet.comparisons:
        errors.extend(_comparison_errors(packet, comparison))
    if packet.key != ticket.key:
        errors.append("packet does not match the issue under review")
    if packet.action == "comment_only":
        if packet.verdict not in VERDICTS - {"duplicate", "already_fixed"}:
            errors.append("duplicate/fixed findings require the full advisory proof gate")
        if packet.verdict in ("still_valid", "no_longer_valid"):
            errors.extend(input_errors(ticket, require_customer_coverage=False))
            if packet.invalid_evidence:
                errors.append("invalid evidence must be reconciled before a validity finding")
            errors.extend(
                _validation_errors(
                    packet, "persists" if packet.verdict == "still_valid" else "resolved"
                )
            )
            errors.extend(
                _contradiction_errors(
                    packet, "persists" if packet.verdict == "still_valid" else "resolved"
                )
            )
            if packet.independent_passes > 0 and packet.agreement is not True:
                errors.append("independent reviews disagree; validity remains unclear")
            if packet.verdict == "no_longer_valid":
                errors.extend(_proof_errors(packet))
                if not any(
                    item.type in ("code", "doc", "release_note", "commit")
                    for item in _claim_evidence(packet, "scopeRemoval")
                ):
                    errors.append("no-longer-valid finding needs direct scope-removal evidence")
        return errors
    expected = {"duplicate": "propose_close_duplicate", "already_fixed": "propose_close_fixed"}
    if packet.action not in CLOSE_ACTIONS or packet.action != expected.get(packet.verdict):
        return errors + ["unsupported triage action/verdict"]
    errors.extend(input_errors(ticket))
    if _release_tuple(packet.current_release) is None:
        errors.append("release under review is not numerically comparable")
    if ticket.is_done:
        errors.append("ticket is already Done")
    if packet.invalid_evidence:
        errors.append("invalid evidence must be reconciled before a close")
    if not packet.evidence or any(
        _evidence_from(item.to_dict()) is None for item in packet.evidence
    ):
        errors.append("missing or invalid cited evidence")
    if not any(item.strength == "direct" for item in packet.evidence):
        errors.append("close proposal has no direct evidence")
    if packet.independent_passes < 2 or packet.agreement is not True:
        errors.append("close proposal lacks two agreeing independent passes")
    threshold = (
        DUPLICATE_CLOSE_THRESHOLD if packet.verdict == "duplicate" else FIXED_CLOSE_THRESHOLD
    )
    if not math.isfinite(packet.confidence) or not threshold <= packet.confidence <= 0.98:
        errors.append(f"confidence does not meet the {threshold:.2f} close gate")
    errors.extend(_proof_errors(packet))
    if packet.verdict == "duplicate":
        target = next((c for c in packet.duplicate_candidates if c.key == packet.target), None)
        if not JIRA_KEY_RE.fullmatch(packet.target) or packet.target == ticket.key:
            errors.append("duplicate needs one distinct canonical issue")
        if target is None:
            errors.append("canonical issue was not retrieved")
        else:
            if target.same_record:
                errors.append("former/current keys identify the same record, not a duplicate")
            source_time, target_time = (
                parse_datetime(ticket.created),
                parse_datetime(target.created),
            )
            if source_time is None or target_time is None or target_time >= source_time:
                errors.append("canonical issue is not demonstrably older; human selection required")
            if target.duplicate_of or target.resolution.casefold() == "duplicate":
                errors.append(
                    "canonical issue is itself a duplicate; retrieve the authoritative tracker"
                )
            if "candidate duplicates this ticket" in target.reasons:
                errors.append("canonical issue duplicates this ticket; reverse closure refused")
        # A flag on a packet cannot manufacture an outward Jira relationship.
        outward = any(
            link.key == packet.target
            and "duplicate" in link.type.lower()
            and link.direction == "outward"
            for link in ticket.links
        )
        if packet.explicit_duplicate_link and not outward:
            errors.append("outward Duplicate link could not be verified")
        if not any(
            item.type == "jira"
            and item.strength == "direct"
            and _jira_ref(item.ref) == packet.target
            for item in packet.evidence
        ):
            errors.append("duplicate close has no direct citation of the canonical issue")
        if not any(
            item.type == "jira" and _jira_ref(item.ref) == packet.target
            for item in _claim_evidence(packet, "canonical")
        ):
            errors.append("canonical selection needs a direct citation of its tracker")
        for claim in ("sameFailure", "sameTrigger"):
            compared = {
                _jira_ref(item.ref)
                for item in _claim_evidence(packet, claim)
                if item.type == "jira"
            }
            if not {ticket.key, packet.target} <= compared:
                errors.append(f"proof.{claim} must directly cite both compared Jira reports")
    else:
        errors.extend(_contradiction_errors(packet, "resolved"))
        acquired_pulls = [
            pull
            for repo in packet.verification.get("repositories", [])
            for pull in repo.get("pullRequests", [])
        ]
        if (
            packet.verification
            and packet.fix.get("pr")
            and not any(pull.get("ref") == packet.fix["pr"] for pull in acquired_pulls)
        ):
            errors.append("claimed fix PR was not acquired by the supplied verification plan")
        artifacts_read = packet.verification.get("artifacts", [])
        if artifacts_read and not any(
            artifact.get("sourceBinding") == "declared_source_matches"
            for artifact in artifacts_read
        ):
            errors.append("acquired release artifact does not establish inspected source binding")
        for repository in packet.verification.get("repositories", []):
            for pull in repository.get("pullRequests", []):
                if pull.get("ref") == packet.fix.get("pr") and (
                    pull.get("containment") != "contained"
                    or not str(pull.get("diff") or "").strip()
                ):
                    errors.append(
                        "acquired verification does not establish the claimed fix diff and source incorporation"
                    )
        if packet.validation:
            errors.extend(_validation_errors(packet, "resolved"))
        fix = packet.fix
        artifacts = {fix.get("pr"), fix.get("commit")} - {None, ""}
        if not artifacts or not all(
            isinstance(ref, str) and ref.startswith("https://") and valid_ref(ref)
            for ref in artifacts
        ):
            errors.append("fix needs a linked PR or commit")
        if fix.get("merged") is not True:
            errors.append("fix is not confirmed merged/incorporated")
        if fix.get("coversWholeIssue") is not True:
            errors.append("fix does not establish resolution of the whole reported failure")
        if fix.get("released") is not True:
            errors.append("fix is not confirmed released")
        if fix.get("containedInReviewRelease") is not True or _release_tuple(
            str(fix.get("reviewRelease") or "")
        ) != _release_tuple(packet.current_release):
            errors.append("fix inclusion in the exact release under review is unverified")
        release = _release_tuple(str(fix.get("release") or ""))
        current = _release_tuple(packet.current_release)
        if release is None or current is None:
            errors.append("fix/review release is not numerically comparable")
        elif release > current:
            errors.append("fix release is newer than the release under review")
        if not any(
            item.type in ("pr", "commit") and item.ref in artifacts
            for item in _claim_evidence(packet, "fixMatches")
        ):
            errors.append("matching fix needs a direct citation of the named PR or commit")
        if not any(
            item.type == "release_note" for item in _claim_evidence(packet, "releaseContains")
        ):
            errors.append("release inclusion needs direct release evidence")
        if not any(
            item.type in ("pr", "commit", "code", "repro")
            for item in _claim_evidence(packet, "validation")
        ):
            errors.append("validation needs direct regression-test/code or reproduction evidence")
    return errors


def _usable_next_check(packet: Packet) -> bool:
    """A cited investigation question is not proof or an executable instruction."""
    check = packet.next_check
    if packet.verdict != "unclear" or packet.verification_errors or not check:
        return False
    question = check.get("question")
    refs = check.get("refs")
    return bool(
        isinstance(check.get("method"), str)
        and check["method"] in NEXT_CHECK_METHODS
        and isinstance(question, str)
        and 1 < len(question) <= 400
        and question.strip() == question
        and question.endswith("?")
        and not re.search(r"[\r\n]", question)
        and isinstance(refs, list)
        and refs
        and all(
            isinstance(ref, str) and ref in {item.ref for item in packet.evidence} for ref in refs
        )
    )


def next_step_kind(packet: Packet) -> str:
    """Stable intent for generated advice; free-form assessment advice is untrusted."""
    if _release_tuple(packet.current_release) is None:
        return "identify_current_release"
    if (
        packet.verdict == "unclear"
        and packet.verification_errors
        and all(
            "customer-field read coverage is incomplete" in error
            for error in packet.verification_errors
        )
    ):
        return "verify_customer_coverage"
    if packet.verdict == "duplicate":
        return "review_duplicate_recommendation"
    if packet.verdict == "already_fixed":
        return "review_fixed_recommendation"
    if packet.verdict == "still_valid":
        return "trace_validated_failure"
    if packet.verdict == "no_longer_valid":
        return "review_scope_removal"
    if packet.verdict == "needs_repro":
        return "validate_reported_trigger"
    if _usable_next_check(packet):
        return f"investigate_{packet.next_check['method']}"
    if (
        packet.verdict == "unclear"
        and packet.validation.get("result") == "resolved"
        and not _validation_errors(packet)
    ):
        return "identify_fix_provenance"
    if packet.target:
        return "compare_duplicate_reports"
    if packet.fix:
        return (
            "verify_fix_in_current_release"
            if packet.fix.get("pr") or packet.fix.get("commit")
            else "find_fix_evidence"
        )
    if not packet.evidence:
        return "collect_missing_assessment_evidence"
    return "inspect_current_release"


def _next_step(packet: Packet) -> str:
    if next_step_kind(packet) == "verify_customer_coverage":
        return "Retrieve the tenant field map and verify customer fields, labels and links before reviewing closure."
    if _usable_next_check(packet):
        check = packet.next_check
        return (
            f"Investigate ({check['method']}): {_linked_text(check['question'])} Sources: "
            + "; ".join(ref_link(ref) for ref in sorted(set(check["refs"])))
        )
    validation_refs = (
        packet.validation["refs"] if packet.validation and not _validation_errors(packet) else []
    )
    focus = (
        sorted(validation_refs)[0]
        if validation_refs
        else next(
            (
                item.ref
                for item in sorted(packet.evidence, key=lambda item: item.ref)
                if item.strength == "direct"
            ),
            packet.key,
        )
    )
    return {
        "identify_current_release": (
            "Next, identify the current released product version from the authoritative release source."
        ),
        "review_duplicate_recommendation": (
            f"Review the recommendation to retain {ref_link(packet.target)} as the canonical "
            f"tracker and close {ref_link(packet.key)} as its duplicate; human approval is required."
        ),
        "review_fixed_recommendation": (
            f"Review the recommendation to close {ref_link(packet.key)} as fixed in "
            f"{packet.fix.get('release', '')}; human approval is required."
        ),
        "trace_validated_failure": (
            "Prioritize the validated finding for the next y-stream release. Keep this issue open."
        ),
        "review_scope_removal": (
            "Next, compare the documented scope removal against the original reported trigger."
        ),
        "validate_reported_trigger": (
            f"Next, validate the reported trigger on release {packet.current_release} "
            f"using {ref_link(focus)} and record the observed result."
        ),
        "compare_duplicate_reports": (
            "Next, compare the reported failure and trigger in both Jira reports "
            "to resolve the missing duplicate proof."
        ),
        "verify_fix_in_current_release": (
            f"Next, trace the cited change into release {packet.current_release} "
            "to check whether it addresses the reported failure."
        ),
        "find_fix_evidence": (
            "Next, inspect the Jira development records for a fix artifact relevant to the reported failure."
        ),
        "identify_fix_provenance": (
            f"Next, identify the incorporated corrective commit behind {ref_link(focus)} and verify its ancestry "
            f"to release {packet.current_release} before recommending closure."
        ),
        "collect_missing_assessment_evidence": (
            f"Next, inspect {ref_link(packet.key)} to collect the missing assessment evidence."
        ),
        "inspect_current_release": (
            f"Next, inspect the reported failure path in release {packet.current_release} "
            f"using {ref_link(focus)} and record whether the triggering condition remains."
        ),
    }[next_step_kind(packet)]


def _linked_text(value: str) -> str:
    """Render source summaries as text, not executable Markdown or new advice."""
    text = " ".join(value.split())
    # Prose can contain CVE-2025-1234 or SHA-512. Syntactic similarity to a
    # Jira key does not authorize inventing a browse URL for that terminology.
    parts = re.split(
        r"(https://[^\s<>]+|(?<![\w-])(?:RHDHBUGS|RHIDP|RHDHPLAN|RHDHSUPP)-\d+(?![\w-]))",
        text,
    )
    return "".join(
        ref_link(part)
        if valid_ref(part)
        and (
            part.startswith("https://")
            or re.fullmatch(r"(?:RHDHBUGS|RHIDP|RHDHPLAN|RHDHSUPP)-\d+", part)
        )
        else part.replace("[", r"\[").replace("]", r"\]")
        for part in parts
    )


def recommendation_comment(packet: Packet, ticket: Ticket) -> str:
    """Deterministic draft; visibility never implies eligibility or a Jira write."""
    if packet.action not in CLOSE_ACTIONS | {"comment_only"}:
        return ""
    lines = [f"Re: {ref_link(ticket.key)} — {_linked_text(ticket.summary)}", ""]
    investigated = investigation_outcome(packet) not in ("not_recorded", "invalid")
    if investigated:
        # Keep the full scope, comparison history and per-source reasoning in the audit.
        record = packet.investigation
        requirements = record["requirements"]
        decisive = next(
            (item for item in requirements if item["result"] == "violated"), requirements[0]
        )
        lines += [
            f"Finding on {packet.current_release}: {_linked_text(decisive['observed'])}",
            " ".join(ref_link(ref) for ref in decisive["refs"][:2]),
        ]
        if record.get("blocker"):
            lines.append(f"Still missing: {_linked_text(record['blocker'])}")
        method = packet.validation.get("method")
        if method:
            lines.append(f"Validation method: {_linked_text(method)}.")
        if packet.verdict == "duplicate":
            lines.append(f"Canonical issue: {ref_link(packet.target)}")
        elif packet.verdict == "already_fixed":
            lines.append(
                f"Fix in {packet.fix['release']}: {ref_link(packet.fix.get('pr') or packet.fix.get('commit', ''))}"
            )
        if method in {"code", "documentation", "dependency"}:
            lines.append("This check used release artifacts. Runtime behavior was not exercised.")
        if packet.verification_errors:
            lines.append("Review hold: " + _linked_text("; ".join(packet.verification_errors)))
        lines += ["", f"Verdict: {packet.verdict}", f"Recommended next step: {_next_step(packet)}"]
        return "\n".join(lines)
    verdicts = {
        "duplicate": f"The reported failure duplicates {ref_link(packet.target)}.",
        "already_fixed": (
            f"The reported failure is resolved by "
            f"{ref_link(packet.fix.get('pr') or packet.fix.get('commit', ''))}, "
            f"included in release {packet.fix.get('release', '')}."
        ),
        "still_valid": f"The reported failure persists on release {packet.current_release}.",
        "no_longer_valid": (
            f"The reported trigger is outside the current scope on release {packet.current_release}."
        ),
        "needs_repro": "Current-release behavior needs validation; the outcome is unknown.",
        "unclear": "The evidence is incomplete or conflicting; no definitive triage conclusion is established.",
    }
    lines += [
        f"Verdict: {packet.verdict} — {verdicts[packet.verdict]}",
        "",
        "Evidence:",
    ]
    lines.append(f"- {ref_link(ticket.key)} — Jira reports: {_linked_text(ticket.summary)}")
    # Failed gates must not leak an unverified old proof or its conclusion via
    # evidence.why. Those assertions remain available in the local audit.
    limited = bool(packet.verification_errors) and packet.verdict == "unclear"
    for item in sorted(packet.evidence, key=lambda item: (item.ref, item.type, item.why)):
        summary = (
            f"Supplied {item.type} citation; the claimed conclusion has not passed verification."
            if limited
            else _linked_text(item.why)
        )
        qualifier = "Limited source (not proof)" if item.strength == "limited" else "Source summary"
        lines.append(f"- {ref_link(item.ref)} — {qualifier}: {summary}")
    if packet.verdict in ("unclear", "needs_repro"):
        # Collection/reporting may append unrelated data gaps after evaluation;
        # those do not change the adjudication or its deterministic draft.
        reasons = packet.verification_errors or [
            gap
            for gap in packet.gaps
            if gap.startswith(
                (
                    "no assessment",
                    "assessment ",
                    "independent reviews",
                    "invalid evidence",
                    "no cited current-release",
                )
            )
        ]
        reason = "; ".join(reasons) or (
            str(packet.validation.get("summary") or "")
            if packet.validation and not _validation_errors(packet)
            else "no conclusive current-release validation was supplied"
        )
        if packet.verification_errors or (
            not investigated and (not packet.validation or _validation_errors(packet))
        ):
            lines += ["", f"Unknown: {_linked_text(reason.rstrip('.'))}."]
    owner = (
        f"Jira assignee: {_linked_text(ticket.assignee)}"
        if ticket.assignee
        else "No assignee is established by the supplied Jira fields"
    )
    if ticket.team:
        owner += f"; Jira team: {_linked_text(ticket.team)}"
    lines += ["", f"Owner: {owner}."]
    if packet.validation and not limited:
        validation = packet.validation
        validation_errors = _validation_errors(packet)
        accepted = not validation_errors
        refs = validation.get("refs", [])
        refs = refs if isinstance(refs, list) else []
        cited = {item.ref for item in packet.evidence}
        lines += [
            "",
            f"{'Validation' if accepted else 'Validation attempt (not proof)'}: "
            f"{_linked_text(str(validation.get('method') or 'unknown method'))} on release "
            f"{_linked_text(str(validation.get('release') or 'unknown'))}; "
            f"result: {validation['result'] if accepted else 'unknown'} — "
            f"{_linked_text(str(validation.get('summary') or 'No validation summary supplied.'))} "
            + "; ".join(
                ref_link(ref)
                for ref in sorted({ref for ref in refs if isinstance(ref, str) and ref in cited})
            ),
        ]
        if validation_errors:
            lines.append("Validation gaps: " + "; ".join(validation_errors) + ".")
    labels = {
        "sameFailure": "Same failure",
        "sameTrigger": "Same trigger",
        "sameFix": "Same required fix",
        "canonical": "Report to keep open",
        "fixMatches": "The fix",
        "releaseContains": "In the release",
        "validation": "Validation",
        "scopeRemoval": "Why it is gone",
    }
    if packet.verdict in PROOF_FIELDS:
        lines += ["", "Proof:"]
    for name in PROOF_FIELDS.get(packet.verdict, ()):
        claim = packet.proof[name]
        lines.append(
            f"- {labels[name]}: {_linked_text(claim['summary'])} "
            + "; ".join(ref_link(ref) for ref in sorted(set(claim["refs"])))
        )
    lines += [
        "",
        f"Recommended next step: {_next_step(packet)}",
        "",
        (
            "Evidence score: not established — the checks did not settle this, and the release under review was not fully verified. (The score measures citation strength, not a probability.)"
            if packet.verdict in ("unclear", "needs_repro")
            and not (investigated and packet.investigation["status"] == "completed")
            else "Evidence score: findings are limited to the cited scope; the close recommendation is not confirmed. (The score measures citation strength, not a probability.)"
            if packet.verdict == "unclear"
            else f"Evidence score: {packet.confidence:.2f} — a measure of how strong the citations are, not a probability."
        ),
    ]
    return "\n".join(lines)


def evaluate(
    ticket: Ticket,
    candidates: List[DuplicateCandidate],
    assessment: Optional[Assessment],
    current_release: str = "",
    verification: Optional[Dict[str, Any]] = None,
) -> Packet:
    verdict = assessment.verdict if assessment and assessment.verdict in VERDICTS else "unclear"
    matched = assessment is not None and assessment.key == ticket.key
    evidence = (
        [item for item in assessment.evidence if _evidence_from(item.to_dict()) is not None]
        if matched
        else []
    )
    confidence, basis = evidence_confidence(evidence)
    packet = Packet(
        key=ticket.key,
        summary=ticket.summary,
        status=ticket.status,
        priority=ticket.priority,
        story_points=ticket.story_points,
        verdict=verdict,
        confidence=confidence,
        confidence_basis=basis,
        action="comment_only",
        recommended_step="",
        evidence=evidence,
        duplicate_candidates=candidates,
        customer_signals=list(ticket.customer_signals),
        current_release=current_release,
        verification=verification or {},
    )
    if ticket.is_done:
        packet.verdict, packet.action = "unclear", "abstain"
        packet.gaps.append("completed ticket is outside open-bug triage scope")
        if assessment is not None and not matched:
            packet.gaps.append("assessment does not match the issue under review")
        return packet
    if not matched:
        packet.verdict = "unclear"
        if assessment is None:
            packet.gaps.append("no assessment supplied; current-release validation was not checked")
        else:
            packet.gaps.append("assessment does not match the issue under review")
    else:
        packet.notes = assessment.notes
        packet.proof = assessment.proof
        packet.validation = assessment.validation
        packet.next_check = assessment.next_check
        packet.fix_evidence = dict(assessment.fix_evidence)
        packet.comparisons = [dict(item) for item in assessment.comparisons]
        packet.investigation = assessment.investigation
        packet.fix_plan = dict(assessment.fix_plan)
        packet.handoff = dict(assessment.handoff)
        packet.priority_suggestion = dict(assessment.priority_suggestion)
        packet.story_points_suggestion = dict(assessment.story_points_suggestion)
        packet.repro = {"result": assessment.repro_result, "release": assessment.repro_release}
        packet.invalid_evidence = assessment.invalid_evidence
        packet.independent_passes, packet.agreement = (
            assessment.independent_passes,
            assessment.agreement,
        )
    if matched and not assessment.verdict:
        packet.gaps.append("assessment has no verdict; current-release outcome is unknown")
    if matched and not packet.evidence:
        packet.gaps.append("assessment has no valid evidence; current-release outcome is unknown")
        packet.verdict = "unclear"
    if matched and assessment.independent_passes > 0 and assessment.agreement is not True:
        packet.gaps.append(
            "independent reviews disagree or have not agreed; outcome remains unclear"
        )
        if verdict in ("unclear", "needs_repro"):
            packet.verdict = "unclear"
    if matched and packet.invalid_evidence and verdict in ("unclear", "needs_repro"):
        packet.gaps.append("invalid evidence must be reconciled before drawing a conclusion")
        packet.verdict = "unclear"
    if matched and verdict == "duplicate":
        packet.target = assessment.duplicate_of
        packet.explicit_duplicate_link = any(
            link.key == packet.target
            and "duplicate" in link.type.lower()
            and link.direction == "outward"
            for link in ticket.links
        )
        # Candidate scores rank retrieval only. Different wording is not a veto
        # on complete, directly cited semantic proof and agreeing reviews.
        packet.verdict = "duplicate"
        packet.action = "propose_close_duplicate"
    elif matched and verdict == "already_fixed":
        packet.fix = dict(
            pr=assessment.fix_pr,
            commit=assessment.fix_commit,
            release=assessment.fix_release,
            released=assessment.fix_released,
            merged=assessment.fix_merged,
            coversWholeIssue=assessment.fix_covers_whole_issue,
            reviewRelease=assessment.fix_review_release,
            containedInReviewRelease=assessment.fix_contained_in_review,
        )
        packet.verdict = "already_fixed"
        packet.action = "propose_close_fixed"
    packet.verification_errors = verify_packet(packet, ticket)
    if packet.verification_errors:
        packet.gaps.extend(packet.verification_errors)
        if _fix_evidence_errors(packet):
            packet.fix_evidence = {**packet.fix_evidence, "state": "not_established"}
        for comparison in packet.comparisons:
            if _comparison_errors(packet, comparison):
                comparison.update(
                    rejectedRelationship=comparison.get("relationship"),
                    relationship="insufficient_evidence",
                    summary="Supplied comparison failed structural checks; inspect verificationErrors.",
                )
        packet.verdict, packet.action = "unclear", "comment_only"
    if packet.verdict == "needs_repro" and not packet.validation:
        packet.gaps.append("no cited current-release validation result was supplied")
    packet.recommended_step = _next_step(packet)
    classification = packet.investigation.get("classification", {})
    if classification.get("kind") in {"feature", "task", "uncertain"}:
        packet.verdict, packet.action = "unclear", "comment_only"
        packet.handoff = {"outcome": "blocked"}
        packet.recommended_step = "Review issue classification: " + classification["basis"]
    packet.proposed_comment = recommendation_comment(packet, ticket)
    return packet
