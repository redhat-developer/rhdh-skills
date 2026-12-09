"""Select open, untriaged, opted-in bugs in the triage priority order.

Eligibility is opt-in: only bugs carrying the ``rhdh-auto-triage-candidate``
label are picked. Within that population, RHDH-Customer-labelled bugs come
first, oldest first. Non-customer bugs with a Blocker, Critical or Major
priority come next, newest first. Everything else follows, oldest first. Ties
break by Jira key. Operator-named controls bypass the label gate: naming a
key is itself an explicit opt-in.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Iterable, List, Optional

from .model import (
    CANDIDATE_LABEL,
    CUSTOMER_LABELS,
    DEFAULT_AGED_DAYS,
    DEFAULT_SAMPLE_SIZE,
    DEFAULT_SEED,
    TRIAGED_LABEL,
    Ticket,
    age_days,
    parse_datetime,
    validate_issue_key,
)

HIGH_PRIORITIES = {"blocker", "critical", "major"}
_CUSTOMER_LABELS_FOLDED = {label.casefold() for label in CUSTOMER_LABELS}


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
    target_key: str = ""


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


def bug_priority_jqls():
    """The eligible bug set as three disjoint, server-side-ordered partitions.

    Some Jira deployments refuse ``created`` in search output while honoring
    ``ORDER BY created``, so the ordering for the keys-only inventory comes
    from the query, one partition per tier. Concatenated in order, the keys
    are in the triage priority sequence. Every partition requires the
    ``rhdh-auto-triage-candidate`` opt-in label.
    """
    base = (
        "project = RHDHBUGS AND issuetype = Bug AND statusCategory != Done "
        'AND labels = "rhdh-auto-triage-candidate" '
        'AND labels NOT IN ("rhdh-bug-triaged")'
    )
    return [
        (f'{base} AND labels = "RHDH-Customer" ORDER BY created ASC, key ASC', 0),
        (
            f'{base} AND (labels IS EMPTY OR labels NOT IN ("RHDH-Customer")) '
            "AND priority in (Blocker, Critical, Major) "
            "ORDER BY created DESC, key DESC",
            1,
        ),
        (
            f'{base} AND (labels IS EMPTY OR labels NOT IN ("RHDH-Customer")) '
            "AND (priority IS EMPTY OR priority NOT IN (Blocker, Critical, Major)) "
            "ORDER BY created ASC, key ASC",
            2,
        ),
    ]


def exclusion_reason(
    ticket: Ticket, *legacy_selection_args, require_candidate_label: bool = True
) -> str:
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
    if require_candidate_label and CANDIDATE_LABEL not in ticket.labels:
        return f"not opted in: no {CANDIDATE_LABEL} label"
    return ""


def _select_target_key(
    by_key: Dict[str, Ticket],
    config: SelectionConfig,
    as_of: datetime,
) -> tuple[List[Selection], List[Dict[str, str]], int]:
    """Select a single named issue, bypassing only the candidate-label gate.

    All other eligibility checks (project scope, issue type, Done status,
    already-triaged label, readable status) still apply. The comparison
    backlog can contain other issues but the selection never expands beyond
    the named key. Missing, invalid, or ineligible keys stop with a specific
    reason — no batch fallback.
    """
    key = config.target_key
    validate_issue_key(key)

    if key not in by_key:
        raise ValueError(f"named key {key} is not present in the input")

    ticket = by_key[key]
    # Bypass only the candidate-label gate; all other eligibility checks apply.
    reason = exclusion_reason(ticket, require_candidate_label=False)
    if reason:
        raise ValueError(f"named key {key} is not eligible: {reason}")

    selected = [Selection(ticket, "named", stratum_of(ticket), age_days(ticket.created, as_of))]

    # Eligible count still reflects the full population's batch eligibility
    # so downstream stale checks remain consistent.
    eligible_count = sum(1 for t in by_key.values() if not exclusion_reason(t))

    return selected, [], eligible_count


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

    # Named key routing: bypass the candidate-label gate for exactly one key.
    if config.target_key:
        return _select_target_key(by_key, config, as_of)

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
        reason = exclusion_reason(ticket, require_candidate_label=False)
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
