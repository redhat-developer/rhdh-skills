#!/usr/bin/env python3
"""Sprint-number math and report-out deck JQL for /rhdh-team-sprint-summary.

Sprint 3301 started 2026-11-25 and sprints run three weeks, so any date's
sprint number is 3301 plus whole 21-day steps from the anchor. The computed
number is a guess; the board is the truth. The workflow verifies the sprint
name with `acli jira board list-sprints` before running the query.
"""

import argparse
import datetime as dt
import json

ANCHOR_DATE = dt.date(2026, 11, 25)  # first day of sprint 3301
ANCHOR_NUMBER = 3301
SPRINT_DAYS = 21
PROJECTS = "RHIDP, RHDHBUGS, RHDHPLAN"


def normalize_team(team: str) -> str:
    """`RHDH COPE` and `COPE` are the same team inside a sprint name."""
    cleaned = " ".join(team.split())
    prefix = "RHDH "
    if cleaned.upper().startswith(prefix):
        return cleaned[len(prefix) :]
    return cleaned


def sprint_number_for(day: dt.date) -> int:
    """Return the sprint number whose window contains `day`."""
    return ANCHOR_NUMBER + (day - ANCHOR_DATE).days // SPRINT_DAYS


def sprint_window(number: int) -> tuple[dt.date, dt.date]:
    """Return the (start, end) dates of sprint `number`, inclusive."""
    start = ANCHOR_DATE + dt.timedelta(days=(number - ANCHOR_NUMBER) * SPRINT_DAYS)
    return start, start + dt.timedelta(days=SPRINT_DAYS - 1)


def sprint_name(team: str, number: int) -> str:
    """Sprint names are `RHDH <TEAM> <4-digit number>`, e.g. RHDH COPE 3301."""
    return f"RHDH {normalize_team(team).upper()} {number}"


def parse_sprint(value: str | None, team: str | None) -> tuple[int, str]:
    """Accept `3301` (needs a team) or the full name `RHDH COPE 3301`."""
    if value is None:
        if not team:
            raise ValueError("team required when the sprint is defaulted")
        number = sprint_number_for(dt.date.today())
        return number, sprint_name(team, number)
    cleaned = " ".join(value.split())
    if cleaned.isdigit():
        if not team:
            raise ValueError("team required when only a sprint number is given")
        number = int(cleaned)
        return number, sprint_name(team, number)
    name = cleaned.upper()
    try:
        number = int(name.rsplit(" ", 1)[-1])
    except ValueError as exc:
        raise ValueError(f"cannot read a sprint number from {value!r}") from exc
    return number, name


def who_clause(assignee: str | None, team_id: str | None) -> str:
    """JQL fragment selecting a person or a whole team."""
    if team_id:
        return f'"Team[Team]" = "{team_id}"'
    if assignee:
        return f'assignee = "{assignee}"'
    return "assignee = currentUser()"


def build_jql(sprint: str, who: str, span: int, include_wip: bool = False) -> str:
    """Completed issues in one sprint; WIP touched recently with --include-wip."""
    scope = (
        f"(resolution is not empty or updated >= -{span}d)"
        if include_wip
        else "resolution is not empty"
    )
    return (
        f"project in ({PROJECTS})\n"
        f"and {scope}\n"
        f"and {who}\n"
        f'and sprint = "{sprint}"\n'
        "ORDER BY updated ASC"
    )


def build_next_jql(sprint: str, who: str) -> str:
    """Unresolved WIP already parked in the next sprint."""
    return (
        f"project in ({PROJECTS})\n"
        "and resolution is empty\n"
        f"and {who}\n"
        f'and sprint = "{sprint}"\n'
        "ORDER BY updated DESC"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--team",
        help="Team name: COPE or RHDH COPE. Required unless --sprint is a full name",
    )
    parser.add_argument(
        "--sprint",
        help='Sprint: "3301" (needs --team) or "RHDH COPE 3301". Default: current',
    )
    parser.add_argument("--assignee", help="Email; default currentUser()")
    parser.add_argument(
        "--team-id",
        help="Jira team UUID; replaces the assignee clause with a team clause",
    )
    parser.add_argument(
        "--span",
        type=int,
        default=SPRINT_DAYS,
        help="Days back for 'significantly advanced' (default 21)",
    )
    parser.add_argument(
        "--include-wip",
        action="store_true",
        help="Also pick up unresolved issues touched in the last --span days; "
        "default is completed issues only",
    )
    parser.add_argument("--json", action="store_true", help="Structured output")
    args = parser.parse_args()

    team = normalize_team(args.team) if args.team else None
    try:
        number, name = parse_sprint(args.sprint, team)
    except ValueError as exc:
        parser.error(str(exc))

    defaulted = args.sprint is None
    start, end = sprint_window(number)
    who = who_clause(args.assignee, args.team_id)
    next_name = sprint_name(team or name.rsplit(" ", 1)[0], number + 1)
    next_start, next_end = sprint_window(number + 1)

    if args.json:
        print(
            json.dumps(
                {
                    "sprint": name,
                    "sprint_number": number,
                    "defaulted": defaulted,
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "next_sprint": next_name,
                    "next_start": next_start.isoformat(),
                    "next_end": next_end.isoformat(),
                    "who": who,
                    "jql": build_jql(name, who, args.span, args.include_wip),
                    "jql_next": build_next_jql(next_name, who),
                },
                indent=2,
            )
        )
        return

    print(f"Using sprint: {name} ({start} .. {end})")
    if defaulted:
        print("  (defaulted — rerun with --sprint to override)")
    print(f"Next sprint:  {next_name} ({next_start} .. {next_end})")
    print()
    print("JQL — completed issues:" + (" (+WIP)" if args.include_wip else ""))
    print(build_jql(name, who, args.span))
    print()
    print("JQL — next-sprint WIP:")
    print(build_next_jql(next_name, who))


if __name__ == "__main__":
    main()
