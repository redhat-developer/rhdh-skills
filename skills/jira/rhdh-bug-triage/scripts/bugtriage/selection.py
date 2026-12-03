"""Select open, untriaged bugs in the triage priority order.

RHDH-Customer-labelled bugs come first, oldest first. Non-customer bugs with a
Blocker, Critical or Major priority come next, newest first. Everything else
follows, oldest first. Ties break by Jira key.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Iterable, List, Optional

from .model import (
    CUSTOMER_LABELS,
    DEFAULT_AGED_DAYS,
    DEFAULT_SAMPLE_SIZE,
    DEFAULT_SEED,
    TRIAGED_LABEL,
    Ticket,
    age_days,
    normalize_issue,
    parse_datetime,
    validate_issue_key,
)

HIGH_PRIORITIES = {"blocker", "critical", "major"}
_CUSTOMER_LABELS_FOLDED = {label.casefold() for label in CUSTOMER_LABELS}
_PRIORITY_FIELDS = ("created", "priority", "labels")


@dataclass
class Control:
    key: str
    label: str = ""


@dataclass
class SelectionConfig:
    size: int = DEFAULT_SAMPLE_SIZE
    aged_days: int = DEFAULT_AGED_DAYS
    seed: int = DEFAULT_SEED
    controls: List[Control] = field(default_factory=list)
    current_release: str = ""
    scope: str = "all-open"
    all_tickets: bool = False


@dataclass
class Selection:
    ticket: Ticket
    kind: str
    stratum: str
    age_days: Optional[int]
    control_label: str = ""

    def manifest_entry(self) -> Dict[str, object]:
        entry: Dict[str, object] = {
            "key": self.ticket.key,
            "kind": self.kind,
            "stratum": self.stratum,
            "ageDays": self.age_days,
            "summary": self.ticket.summary,
        }
        if self.control_label:
            entry["controlLabel"] = self.control_label
        return entry


def stratum_of(ticket: Ticket) -> str:
    if ticket.team:
        return ticket.team
    if ticket.components:
        return ticket.components[0]
    return "Unowned"


def priority_tier(ticket: Ticket) -> int:
    """0 = customer-labelled, 1 = non-customer high priority, 2 = the rest."""
    labels = {label.casefold() for label in ticket.labels}
    if labels & _CUSTOMER_LABELS_FOLDED:
        return 0
    if ticket.priority.strip().casefold() in HIGH_PRIORITIES:
        return 1
    return 2


def selection_sort_key(ticket: Ticket):
    """Order the eligible population; unreadable dates sort last in every tier."""
    tier = priority_tier(ticket)
    parsed = parse_datetime(ticket.created)
    if parsed is None:
        created = float("inf")
    elif tier == 1:
        created = -parsed.timestamp()
    else:
        created = parsed.timestamp()
    return (tier, created, int(ticket.key.split("-")[1]))


def prioritize_issue_keys(issues: Iterable[Dict[str, object]]) -> List[str]:
    """Order raw search rows (keys-only inventory path) into the priority order.

    Fails loudly when a row cannot see the fields the ordering depends on, so a
    deployment that cannot search priority, labels and created never silently
    falls back to an arbitrary order.
    """
    records = list(issues)
    missing = []
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("prioritization needs issue objects")
        payload = record.get("fields") if isinstance(record.get("fields"), dict) else record
        gaps = [name for name in _PRIORITY_FIELDS if name not in payload]
        if gaps:
            missing.append(str(record.get("key") or "<unknown>") + " (" + ", ".join(gaps) + ")")
    if missing:
        raise ValueError(
            "the Jira search did not return the fields the priority order needs "
            "(created, priority, labels); missing on: " + "; ".join(missing)
        )
    tickets = [normalize_issue(record) for record in records]
    return [ticket.key for ticket in sorted(tickets, key=selection_sort_key)]


def exclusion_reason(ticket: Ticket, *legacy_selection_args) -> str:
    validate_issue_key(ticket.key)
    if not ticket.key.startswith("RHDHBUGS-"):
        return "outside RHDHBUGS project"
    if ticket.issue_type and ticket.issue_type.casefold() != "bug":
        return "issue type is not Bug"
    if TRIAGED_LABEL in ticket.labels:
        return f"already labelled {TRIAGED_LABEL}"
    if ticket.is_done:
        return f"done ({ticket.status or 'unknown status'})"
    if not ticket.status and not ticket.status_category:
        return "status unreadable; cannot establish an open issue"
    return ""


def select_sample(
    tickets: Iterable[Ticket],
    config: SelectionConfig,
    as_of: datetime,
) -> tuple[List[Selection], List[Dict[str, str]], int]:
    """Return selected tickets, exclusions, and the eligible population size."""
    if config.size < 0:
        raise ValueError("sample size must be nonnegative")
    by_key: Dict[str, Ticket] = {}
    for ticket in tickets:
        validate_issue_key(ticket.key)
        if ticket.key in by_key:
            raise ValueError(f"duplicate issue key in selection: {ticket.key}")
        by_key[ticket.key] = ticket

    control_keys = {control.key for control in config.controls}
    if len(control_keys) != len(config.controls):
        raise ValueError("duplicate control issue keys")
    for key in control_keys:
        validate_issue_key(key)
    eligible: List[Ticket] = []
    excluded: List[Dict[str, str]] = []
    for key in sorted(by_key):
        ticket = by_key[key]
        reason = exclusion_reason(ticket)
        if reason:
            # Report control exclusions once, in the control loop below.
            if key not in control_keys:
                excluded.append({"key": key, "reason": reason})
            continue
        eligible.append(ticket)

    eligible.sort(key=selection_sort_key)
    candidates = [t for t in eligible if t.key not in control_keys]
    if not config.all_tickets:
        candidates = candidates[: config.size]
    selected = [
        Selection(t, "all-open", stratum_of(t), age_days(t.created, as_of)) for t in candidates
    ]

    for control in config.controls:
        ticket = by_key.get(control.key)
        if ticket is None:
            excluded.append({"key": control.key, "reason": "control not present in the export"})
            continue
        reason = exclusion_reason(ticket)
        if reason:
            excluded.append(
                {
                    "key": control.key,
                    "reason": f"control is {reason}",
                }
            )
            continue
        selected.append(
            Selection(
                ticket=ticket,
                kind="control",
                stratum=stratum_of(ticket),
                age_days=age_days(ticket.created, as_of),
                control_label=control.label,
            )
        )

    return selected, excluded, len(eligible)
