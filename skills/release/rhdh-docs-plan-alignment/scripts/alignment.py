#!/usr/bin/env python3
"""Docs-plan alignment forensics for one RHDH release.

Reads RHDHPLAN and RHIDP through acli and reports where the RHDH
Documentation team's plan diverges from engineering commitments for one
release, worst first:

1. unscoped        -- in-plan Features carrying the Documentation component
                      with no docs-team issue anywhere in their subtree;
2. unlabeled       -- Features whose docs issues exist but none carries the
                      must-have or nice-to-have label;
3. stuck           -- docs-team Features still on the rhdh-x.y-candidate
                      label without the release fix version;
4. orphans         -- labeled docs issues with the fix version whose parent
                      chain reaches no Feature in the plan;
5. missing version -- labeled docs issues under in-plan Features but without
                      the release fix version;
6. in scope        -- the docs team's must-have and nice-to-have issues for
                      the release, each with its parent Feature.

Team membership is filtered in JQL (`Team[Team] = "<cloud id>"`), so the
walk classifies thousands of subtree issues through searches alone; acli
views — the expensive call — run only for the small subsets that need
fields JQL search cannot return. Read-only: no Jira write, no file outside
stdout/stderr.

Usage:
    uv run scripts/alignment.py --release 2.2
    uv run scripts/alignment.py --release 2.2 --json
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import quote

JIRA_BROWSE = "https://redhat.atlassian.net/browse/"

DOCS_TEAM = "RHDH Documentation"  # Team field (customfield_10001) .name value
DOC_COMPONENT = "Documentation"
LABEL_MUST = "must-have"
LABEL_NICE = "nice-to-have"

PRIORITY_RANK = {"Blocker": 0, "Critical": 1, "Major": 2, "Normal": 3, "Minor": 4}
UNSET_PRIORITY = "Undefined"

# Resolved and dropped issues (Done, Obsolete, Duplicate, Won't Do, ...) all
# carry a resolution; the report shows open work only.
OPEN_JQL = "resolution is EMPTY"

MAX_DEPTH = 5  # feature -> epic -> story -> sub-task covers the docs subtree
CHUNK_KEYS = 40  # keys per `parent in (...)` / `issuekey in (...)` query
KEY_QUERY_CHUNK = 100  # keys per classification query
DEFAULT_LIMIT = 1000
SEARCH_TIMEOUT = 180
VIEW_TIMEOUT = 30
VIEW_WORKERS = 16  # concurrent acli views; measured safe against Jira rate limits
SEARCH_WORKERS = 8  # concurrent acli searches: per-feature walks, level chunks
BOOTSTRAP_VIEWS = 20  # issues viewed per window while learning the team id
BOOTSTRAP_WINDOWS = 5  # windows tried per bootstrap strategy
SEARCH_FIELDS = "key,summary,status,priority,issuetype,labels"

# ---------------------------------------------------------------------------
# The `customfield_*` IDs below are live-Jira instance facts, not code. They
# must match the RHDH Jira site, and a stale copy fails SILENTLY: the extractor
# reads a field that does not exist and yields "" or None, so the caller reports
# missing data instead of an error.
#
# Authoritative table:  skills/reference/rhdh-jira-api/references/fields.md
# Check a copy against live Jira:
#     acli jira workitem view RHIDP-1 --fields '*all' --json
#
# The duplication is deliberate — this script must run installed alone. Guard:
#     skills/reference/rhdh-jira-api/scripts/validate_field_ids.py
# Run it with no arguments to check every copy against fields.md offline, or with
# --live to check fields.md against Jira. Run it after editing any ID here.
# ---------------------------------------------------------------------------
FIELDS = {
    "key": lambda i: i.get("key", ""),
    "summary": lambda i: _f(i, "summary", ""),
    "status": lambda i: _name(i, "status"),
    "priority": lambda i: _name(i, "priority"),
    "issuetype": lambda i: _name(i, "issuetype"),
    "project": lambda i: (
        _f(i, "project", {}).get("key", "")
        if isinstance(_f(i, "project"), dict)
        else str(_f(i, "project", ""))
    ),
    "labels": lambda i: sorted(_f(i, "labels", []) or []),
    "components": lambda i: [
        c.get("name", "") for c in _f(i, "components", []) or [] if isinstance(c, dict)
    ],
    "fix_versions": lambda i: [
        v.get("name", "") for v in _f(i, "fixVersions", []) or [] if isinstance(v, dict)
    ],
    "team": lambda i: _name(i, "customfield_10001"),
    "parent": lambda i: parent_key(i),
    "parent_link": lambda i: _link_key(_f(i, "customfield_10018")),
}


def _f(issue: dict, field: str, default: Any = None) -> Any:
    """Get field from issue.fields or top level."""
    return issue.get("fields", {}).get(field, issue.get(field, default))


def _name(issue: dict, field: str) -> str:
    """Get .name from a nested object field."""
    val = _f(issue, field)
    if isinstance(val, dict):
        return str(val.get("name", val.get("value", "")))
    return str(val) if val is not None else ""


def _link_key(value: Any) -> str:
    """Read a Parent Link value that may be a bare key or an object."""
    if isinstance(value, dict):
        return str(value.get("key", ""))
    return str(value) if value else ""


def parent_key(issue: dict) -> str:
    """Native parent key, else the Parent Link key (epic -> feature)."""
    parent = _f(issue, "parent")
    if isinstance(parent, dict) and parent.get("key"):
        return str(parent["key"])
    return _link_key(_f(issue, "customfield_10018"))


def get(issue: dict, field: str) -> Any:
    """Extract one field through the FIELDS table."""
    extractor = FIELDS.get(field)
    return extractor(issue) if extractor else _f(issue, field, "")


# ---------------------------------------------------------------------------
# acli adapter
# ---------------------------------------------------------------------------


def find_acli() -> str | None:
    """Return the path to the Atlassian CLI, or None."""
    return shutil.which("acli")


def make_search(acli: str, limit: int) -> Callable[[str], list[dict]]:
    """Build a search(jql) -> basic issues function over acli.

    acli search cannot return team, parent, fix versions, or components, so
    those are either filtered in JQL or fetched through view; everything the
    report rows display comes from these basic fields.
    """

    def search(jql: str) -> list[dict]:
        result = subprocess.run(
            [
                acli,
                "jira",
                "workitem",
                "search",
                "--jql",
                jql,
                "--fields",
                SEARCH_FIELDS,
                "--json",
                "--limit",
                str(limit),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=SEARCH_TIMEOUT,
        )
        if result.returncode != 0:
            raise RuntimeError(f"acli search failed: {result.stderr.strip()[:400]}")
        raw = json.loads(result.stdout)
        if isinstance(raw, dict):
            raw = raw.get("issues", raw.get("values", []))
        return list(raw or [])

    return search


def make_view_many(acli: str, workers: int = VIEW_WORKERS) -> Callable[[list[str]], dict]:
    """Build a view_many(keys) -> {key: issue or None} function over acli.

    One `acli view` per issue is the most expensive call in this report, so
    views run in a bounded thread pool and only the subsets that need
    JQL-unavailable fields are viewed at all.
    """

    def one(key: str) -> tuple[str, dict | None]:
        try:
            result = subprocess.run(
                [acli, "jira", "workitem", "view", key, "--fields", "*all", "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=VIEW_TIMEOUT,
            )
            if result.returncode != 0 or not result.stdout:
                return key, None
            data = json.loads(result.stdout)
            if isinstance(data, list):
                data = data[0] if data else None  # an empty list is a miss
            return key, data
        except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError):
            return key, None

    def view_many(keys: list[str]) -> dict:
        keys = list(dict.fromkeys(keys))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return dict(pool.map(one, keys))

    return view_many


# ---------------------------------------------------------------------------
# Alignment computation
# ---------------------------------------------------------------------------


RELEASE_PATTERN = r"^\d+\.\d+(\.\d+)?$"


def normalize_release(release: str) -> tuple[str, str]:
    """Split a user-facing release into its Jira fix version and candidate label.

    Jira names releases x.y.0; the candidate label on RHDHPLAN Features is
    rhdh-x.y-candidate. Only digits and dots are accepted — the value is
    interpolated into JQL, so anything else is rejected rather than escaped.
    """
    if not re.match(RELEASE_PATTERN, release.strip()):
        raise ValueError(
            f"release must look like 2.2 or 2.2.0, not {release!r}; the value "
            "is interpolated into JQL, so only digits and dots are accepted"
        )
    release = release.strip()
    parts = release.split(".")
    if len(parts) == 2 and all(p.isdigit() for p in parts):
        fix_version = f"{release}.0"
    else:
        fix_version = release
    head = fix_version.split(".")[:2]
    return fix_version, f"rhdh-{'.'.join(head)}-candidate"


def priority_rank(priority: str) -> int:
    """Sort rank for a Jira priority name; unset sorts last."""
    return PRIORITY_RANK.get((priority or "").strip(), len(PRIORITY_RANK))


def display_priority(priority: str) -> str:
    return priority.strip() if priority and priority.strip() else UNSET_PRIORITY


def is_labeled(issue: dict) -> bool:
    labels = get(issue, "labels")
    return LABEL_MUST in labels or LABEL_NICE in labels


def team_identity(issue: dict) -> tuple[str, str]:
    """(cloud id, name) from a viewed issue's Team field."""
    team = _f(issue, "customfield_10001")
    if isinstance(team, dict):
        return str(team.get("id", "")), str(team.get("name", ""))
    return "", ""


def resolve_docs_team_id(
    search: Callable[[str], list[dict]],
    view_many: Callable[[list[str]], dict],
    fix_version: str,
    feature_keys: list[str],
) -> str:
    """Learn the docs team's cloud id for `Team[Team]` JQL.

    The id is an instance fact that can drift, so it is read at runtime from
    a member issue instead of hardcoded. Docs-scoped issues are found by the
    must-have/nice-to-have labels; failing that, any team-bearing child of a
    doc-impacted Feature is tried, chunked over all such Features. Each
    strategy's matches are viewed in windows, because the first results are
    not guaranteed to be docs-team work.
    """
    strategies = [
        f'labels in ("{LABEL_MUST}", "{LABEL_NICE}") AND fixVersion = "{fix_version}"',
        f'labels in ("{LABEL_MUST}", "{LABEL_NICE}")',
    ]
    for start in range(0, len(feature_keys), CHUNK_KEYS):
        chunk = ", ".join(feature_keys[start : start + CHUNK_KEYS])
        strategies.append(
            f"Team[Team] is not EMPTY AND (parent in ({chunk}) OR 'Parent Link' in ({chunk}))"
        )
    for jql in strategies:
        found = [str(i.get("key", "")) for i in search(jql) if i.get("key")]
        max_views = BOOTSTRAP_VIEWS * BOOTSTRAP_WINDOWS
        for start in range(0, min(len(found), max_views), BOOTSTRAP_VIEWS):
            window = found[start : start + BOOTSTRAP_VIEWS]
            for _, issue in view_many(window).items():
                team_id, name = team_identity(issue or {})
                if team_id and name.casefold() == DOCS_TEAM.casefold():
                    return team_id
    raise RuntimeError(
        "could not resolve the RHDH Documentation team id: no must-have or "
        "nice-to-have issue to read it from. Invoke /rhdh-jira-api to view an "
        "issue on the docs team, then retry once one exists."
    )


def feature_subtree(
    feature_key: str, search: Callable[[str], list[dict]]
) -> tuple[list[dict], bool]:
    """Every non-sub-task descendant of one Feature, from basic searches.

    Children match either the native parent field or the Parent Link (epic ->
    feature), so the doc epic the Jira automation creates and any docs issue
    hung directly under an eng epic are both found. Team classification of
    what this returns happens later, in JQL, over the collected keys.

    Returns (descendants, hit_depth_cap); the cap flag is true when the walk
    stopped at MAX_DEPTH rather than running out of children, so the report
    can say so instead of silently under-walking.
    """
    descendants: list[dict] = []
    seen = {feature_key}
    frontier = [feature_key]
    for _ in range(MAX_DEPTH):
        if not frontier:
            break
        children: list[dict] = []
        for start in range(0, len(frontier), CHUNK_KEYS):
            keys = ", ".join(frontier[start : start + CHUNK_KEYS])
            children.extend(search(f"parent in ({keys}) OR 'Parent Link' in ({keys})"))
        fresh = [
            c
            for c in children
            if c.get("key")
            and c["key"] not in seen
            # Sub-tasks are eng granularity: no labeled docs issue is one, and
            # the labeled sections read the fix-version query, not this walk.
            and str(_name(c, "issuetype")).casefold() != "sub-task"
        ]
        if not fresh:
            break
        seen.update(str(c["key"]) for c in fresh)
        descendants.extend(fresh)
        frontier = [str(c["key"]) for c in fresh]
    else:
        # The loop exhausted MAX_DEPTH with a frontier still to walk.
        return descendants, bool(frontier)
    return descendants, False


def matching_keys(
    keys: list[str],
    prefix_jql: str,
    search: Callable[[str], list[dict]],
) -> set[str]:
    """Which of `keys` match `prefix_jql`, asked in chunked bulk queries.

    The chunks are independent, so they run through the search pool; with a
    thousand walked keys this is the difference between one slow serial
    sweep and a few seconds.
    """
    chunks = [
        ", ".join(keys[start : start + KEY_QUERY_CHUNK])
        for start in range(0, len(keys), KEY_QUERY_CHUNK)
    ]
    with ThreadPoolExecutor(max_workers=SEARCH_WORKERS) as pool:
        found = pool.map(lambda chunk: search(f"{prefix_jql} AND issuekey in ({chunk})"), chunks)
    return {i["key"] for batch in found for i in batch}


def root_feature(issue: dict, view: Callable[[str], dict | None], cache: dict[str, dict]) -> str:
    """Walk the parent chain up to the owning RHDHPLAN Feature, or ''."""
    current = issue
    for _ in range(MAX_DEPTH):
        if get(current, "project").upper() == "RHDHPLAN" and get(
            current, "issuetype"
        ).casefold() in ("feature", "feature request"):
            return str(get(current, "key"))
        key = parent_key(current)
        if not key:
            return ""
        if key not in cache:
            cache[key] = view(key) or {}
        if not cache[key]:
            return ""
        current = cache[key]
    return ""


def row(
    issue: dict,
    parent: str = "",
    fix_versions: list[str] | None = None,
    parent_summary: str = "",
) -> dict:
    """Flatten an issue into one report row."""
    key = str(get(issue, "key"))
    return {
        "key": key,
        "url": f"{JIRA_BROWSE}{key}",
        "summary": str(get(issue, "summary")),
        "priority": display_priority(str(get(issue, "priority"))),
        "status": str(get(issue, "status")),
        "type": str(get(issue, "issuetype")),
        "labels": get(issue, "labels"),
        "fix_versions": fix_versions if fix_versions is not None else get(issue, "fix_versions"),
        "parent_feature": parent,
        "parent_summary": parent_summary,
    }


def build_report(
    release: str,
    fix_version: str,
    candidate_label: str,
    search: Callable[[str], list[dict]],
    view_many: Callable[[list[str]], dict],
) -> dict:
    """Compute every alignment section for one release."""
    queries: list[str] = []
    sources: dict[str, str] = {}
    truncated = False
    unreadable: set[str] = set()
    cache: dict[str, dict] = {}
    run_lock = threading.Lock()  # run() is called from the search pools

    def run(jql: str, source: str | None = None) -> list[dict]:
        nonlocal truncated
        with run_lock:
            queries.append(jql)
            if source:
                sources[source] = jql
        found = search(jql)
        with run_lock:
            if len(found) >= DEFAULT_LIMIT:
                truncated = True
        return found

    def fetch(missing: list[str]) -> dict[str, dict]:
        """View a small subset, cache it, and record the unreadable keys."""
        if not missing:
            return {}
        print(f"  viewing {len(missing)} issue(s)...", file=sys.stderr)
        fetched = view_many(missing)
        for key in missing:
            cache[key] = fetched.get(key) or {}
            if not cache[key]:
                unreadable.add(key)
        return {k: v for k, v in cache.items() if v}

    def view_one(key: str) -> dict | None:
        return fetch([key]).get(key)

    # In-plan Features: fix version is the commitment. Resolved and dropped
    # Features (Done, Obsolete, Duplicate, ...) are excluded — the report
    # shows open work only.
    features = run(
        f'project = RHDHPLAN AND issuetype = Feature AND fixVersion = "{fix_version}"'
        f" AND {OPEN_JQL}",
        source="in_plan",
    )
    in_plan = {str(get(f, "key")) for f in features}

    def summary_of(key: str) -> str:
        """A Feature's summary: from the plan query, or the root-walk cache
        for Features outside the plan (orphans attach to those)."""
        if not key:
            return ""
        for f in features:
            if str(get(f, "key")) == key:
                return str(get(f, "summary"))
        return str(get(cache.get(key) or {}, "summary"))

    doc_keys = {
        i["key"]
        for i in run(
            f'project = RHDHPLAN AND issuetype = Feature AND fixVersion = "{fix_version}"'
            f' AND component = "{DOC_COMPONENT}" AND {OPEN_JQL}',
            source="doc_impacted",
        )
    }
    doc_impacted = [f for f in features if f["key"] in doc_keys]

    # Docs-team membership moves into JQL from here on.
    team_id = resolve_docs_team_id(run, view_many, fix_version, [f["key"] for f in doc_impacted])
    team_jql = f'Team[Team] = "{team_id}"'
    # A reader-runnable JQL for the missing-fix-version section: its rows come
    # from the walk plus a set difference, so no executed query shows them.
    sources["missing_fix"] = (
        f'labels in ("{LABEL_MUST}", "{LABEL_NICE}") AND {team_jql} AND {OPEN_JQL}'
        f' AND (fixVersion != "{fix_version}" OR fixVersion is EMPTY)'
    )

    # Structure walk of every doc-impacted Feature, in parallel; every issue
    # found under one Feature belongs to it, so lineage is by construction.
    depth_capped: list[str] = []
    with ThreadPoolExecutor(max_workers=SEARCH_WORKERS) as pool:
        walked = list(
            pool.map(
                lambda feature: feature_subtree(feature, run), [f["key"] for f in doc_impacted]
            )
        )
    subtrees: dict[str, list[dict]] = {}
    for feature, (issues, capped) in zip(doc_impacted, walked):
        key = str(get(feature, "key"))
        subtrees[key] = issues
        if capped:
            depth_capped.append(key)
    key_to_root = {
        str(get(issue, "key")): feature for feature, issues in subtrees.items() for issue in issues
    }

    # Classify the walked keys in JQL: docs-team, team-unset, and unresolved.
    # Completed docs work still counts as evidence that a Feature was engaged;
    # only open work is flagged or listed.
    subtree_keys = sorted(key_to_root)
    docs_keys = matching_keys(subtree_keys, team_jql, run)
    unset_keys = matching_keys(subtree_keys, "Team[Team] is EMPTY", run)
    open_docs_keys = matching_keys(sorted(docs_keys), OPEN_JQL, run)

    # Sections 1, 2, and the missing-fix-version note, per Feature.
    unscoped: list[dict] = []
    engaged_unlabeled: list[dict] = []
    labeled_missing_keys: set[str] = set()
    for feature in doc_impacted:
        key = str(get(feature, "key"))
        issues = subtrees.get(key, [])
        docs_issues = [d for d in issues if str(get(d, "key")) in docs_keys]
        if not docs_issues:
            feature_row = row(feature, fix_versions=[fix_version])
            # Issues with no Team set are invisible to docs detection; name
            # them so "no docs work" is never asserted over unreadable evidence.
            feature_row["unattributed_children"] = sorted(
                str(get(d, "key")) for d in issues if str(get(d, "key")) in unset_keys
            )
            unscoped.append(feature_row)
            continue
        open_docs = [d for d in docs_issues if str(get(d, "key")) in open_docs_keys]
        if open_docs and not any(is_labeled(d) for d in open_docs):
            engaged_unlabeled.append(
                {
                    "feature": row(feature, fix_versions=[fix_version]),
                    "docs_issues": sorted(
                        (row(d, key, parent_summary=summary_of(key)) for d in open_docs),
                        key=lambda r: priority_rank(r["priority"]),
                    ),
                }
            )
        labeled_missing_keys.update(str(get(d, "key")) for d in open_docs if is_labeled(d))

    # Labeled docs issues with the fix version: in scope, or orphaned.
    labeled = run(
        f'labels in ("{LABEL_MUST}", "{LABEL_NICE}") AND fixVersion = "{fix_version}"'
        f" AND {team_jql} AND {OPEN_JQL}",
        source="labeled",
    )
    must_have: list[dict] = []
    nice_to_have: list[dict] = []
    orphans: list[dict] = []
    for issue in labeled:
        key = str(get(issue, "key"))
        if key in key_to_root:
            root = key_to_root[key]
        else:
            # The basic search payload carries no parent; start the walk
            # from the viewed issue.
            root = root_feature(view_one(key) or issue, view_one, cache)
            if root in in_plan:
                # Attached to an in-plan Feature the walk did not reach (for
                # example a docs sub-task); count it as in scope regardless.
                pass
            else:
                orphans.append(
                    row(issue, root, fix_versions=[fix_version], parent_summary=summary_of(root))
                )
                continue
        target = must_have if LABEL_MUST in get(issue, "labels") else nice_to_have
        target.append(row(issue, root, fix_versions=[fix_version], parent_summary=summary_of(root)))

    # Labeled docs issues under walked Features but without the fix version.
    labeled_fix_keys = {str(get(i, "key")) for i in labeled}
    missing = sorted(labeled_missing_keys - labeled_fix_keys)
    viewed_missing = fetch(missing)
    labeled_missing_fix = [
        row(
            viewed_missing.get(k) or next(i for i in subtrees[key_to_root[k]] if i["key"] == k),
            key_to_root[k],
            parent_summary=summary_of(key_to_root[k]),
        )
        for k in missing
    ]

    # Backstop: docs-team Features stuck on the candidate label. JQL narrows
    # to docs candidates; views settle the exact fix-version check.
    candidates = run(
        f'project = RHDHPLAN AND issuetype = Feature AND labels = "{candidate_label}"'
        f" AND {team_jql} AND {OPEN_JQL}",
        source="candidates",
    )
    viewed_candidates = fetch([str(get(c, "key")) for c in candidates])
    stuck = []
    for candidate in candidates:
        key = str(get(candidate, "key"))
        viewed = viewed_candidates.get(key)
        # An unreadable candidate is skipped, not guessed: a failed view has
        # no fix versions, which would fabricate a stuck row.
        if viewed is not None and fix_version not in get(viewed, "fix_versions"):
            stuck.append(row(viewed))

    caveats = []
    if truncated:
        caveats.append(
            f"at least one query returned the {DEFAULT_LIMIT}-issue limit; counts are floors"
        )
    if depth_capped:
        keys = ", ".join(depth_capped)
        caveats.append(
            f"the subtree walk stopped at depth {MAX_DEPTH} under {len(depth_capped)} "
            f"Feature(s): {keys}; deeper issues were not classified"
        )
    if unreadable:
        caveats.append(
            f"could not read {len(unreadable)} issue(s): {', '.join(sorted(unreadable))}; "
            "their fix versions are unverified"
        )

    def order(r: dict) -> tuple[int, str]:
        return (priority_rank(r["priority"]), r["key"])

    return {
        "release": release,
        "fix_version": fix_version,
        "candidate_label": candidate_label,
        "docs_team_id": team_id,
        "read_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "queries": queries,
        "sources": sources,
        "caveats": caveats,
        "unscoped": sorted(unscoped, key=order),
        "engaged_unlabeled": sorted(engaged_unlabeled, key=lambda g: order(g["feature"])),
        "stuck_candidates": sorted(stuck, key=order),
        "orphans": sorted(orphans, key=order),
        "labeled_missing_fix": sorted(labeled_missing_fix, key=order),
        "must_have": sorted(must_have, key=order),
        "nice_to_have": sorted(nice_to_have, key=order),
    }


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _feature_table(rows: list[dict]) -> str:
    lines = ["| Feature | Priority | Status | Summary |", "|---|---|---|---|"]
    lines.extend(
        f"| [{r['key']}]({r['url']}) | {r['priority']} | {r['status']} | {r['summary']} |"
        for r in rows
    )
    return "\n".join(lines)


def _issue_table(rows: list[dict], *, parent: bool = False) -> str:
    header = (
        "| Issue | Type | Priority | Status | Summary | Parent feature |"
        if parent
        else "| Issue | Type | Priority | Status | Summary |"
    )
    lines = [header, "|" + "---|" * (6 if parent else 5)]
    for r in rows:
        cells = [
            f"[{r['key']}]({r['url']})",
            r["type"],
            r["priority"],
            r["status"],
            r["summary"],
        ]
        if parent:
            # The parent cell carries its own summary after the key link, so
            # the issue's Summary column and the parent's stay distinct.
            if r["parent_feature"]:
                parent_text = f"[{r['parent_feature']}]({JIRA_BROWSE}{r['parent_feature']})"
                if r.get("parent_summary"):
                    parent_text += f" — {r['parent_summary']}"
                cells.append(parent_text)
            else:
                cells.append("—")
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def jql_link(jql: str) -> str:
    """A Jira search URL that re-runs one of the report's queries."""
    return f"https://redhat.atlassian.net/issues/?jql={quote(jql)}"


def population_line(report: dict, source: str, label: str, note: str) -> str:
    """One 'Population:' validation line for a report section, or ''."""
    jql = report.get("sources", {}).get(source)
    if not jql:
        return ""
    return f"Population: [{label}]({jql_link(jql)}) — {note}"


def render_markdown(report: dict) -> str:
    """Render the report as the conversation-facing markdown answer."""
    out: list[str] = []
    out.append(f"# Docs plan alignment — RHDH {report['release']}")
    out.append("")
    out.append(
        f"Fix version `{report['fix_version']}`, candidate label "
        f"`{report['candidate_label']}`. Read at {report['read_at']}."
    )
    out.append("")
    out.append(
        "Resolved and dropped issues are excluded — every list is open work. "
        "Completed docs work still counts as evidence a Feature was engaged."
    )
    out.append("")
    line = population_line(
        report, "in_plan", "open in-plan Features", "fix version is the commitment"
    )
    if line:
        out.append(line)
        out.append("")

    out.append("## Needs attention")
    out.append("")
    out.append("### Doc-impacted Features with no docs work")
    out.append("")
    line = population_line(
        report,
        "doc_impacted",
        "open doc-impacted Features",
        "whether docs work exists underneath comes from walking each Feature's "
        "subtree (parent and Parent Link) and classifying teams in JQL, not "
        "from a single query",
    )
    if line:
        out.append(line)
        out.append("")
    body = (
        _feature_table(report["unscoped"])
        if report["unscoped"]
        else "_None — every doc-impacted Feature has docs work underneath._"
    )
    out.append(body)
    for r in report["unscoped"]:
        children = r.get("unattributed_children") or []
        if children:
            keys = ", ".join(f"[{k}]({JIRA_BROWSE}{k})" for k in children)
            out.append("")
            out.append(
                f"- {r['key']}: {len(children)} subtree issue(s) carry no Team, so the "
                f"scan cannot tell whether they are docs work: {keys}"
            )
    out.append("")

    out.append("### Open docs work with no must-have or nice-to-have label")
    out.append("")
    line = population_line(
        report,
        "doc_impacted",
        "open doc-impacted Features",
        "docs work under each Feature and its labels come from the subtree "
        "walk, not from a single query",
    )
    if line:
        out.append(line)
        out.append("")
    if report["engaged_unlabeled"]:
        for group in report["engaged_unlabeled"]:
            f = group["feature"]
            out.append(
                f"**[{f['key']}]({f['url']}) — {f['summary']} ({f['priority']}, {f['status']})**"
            )
            out.append("")
            out.append(_issue_table(group["docs_issues"]))
            out.append("")
    else:
        out.append("_None — every engaged Feature has a scoped docs issue._")
        out.append("")

    out.append("### Docs-team Features stuck on the candidate label")
    out.append("")
    line = population_line(
        report,
        "candidates",
        "open docs-team candidate Features",
        "the missing fix version is checked per issue by reading it back",
    )
    if line:
        out.append(line)
        out.append("")
    body = (
        _feature_table(report["stuck_candidates"])
        if report["stuck_candidates"]
        else "_None — no docs-team Feature is waiting on a fix version._"
    )
    out.append(body)
    out.append("")

    out.append("### Labeled docs issues attached to nothing in the plan")
    out.append("")
    line = population_line(
        report,
        "labeled",
        "open labeled docs issues with the fix version",
        "attachment to a Feature comes from the subtree walk; issues the walk "
        "did not reach were traced up their parent chain",
    )
    if line:
        out.append(line)
        out.append("")
    body = (
        _issue_table(report["orphans"], parent=True)
        if report["orphans"]
        else "_None — every labeled docs issue reaches an in-plan Feature._"
    )
    out.append(body)
    out.append("")

    out.append("### Labeled docs issues missing the fix version")
    out.append("")
    line = population_line(
        report,
        "missing_fix",
        "open labeled docs issues without the fix version",
        "this link shows that population across all Features; the section "
        "further restricts it to the doc-impacted subtree walk",
    )
    if line:
        out.append(line)
        out.append("")
    body = (
        _issue_table(report["labeled_missing_fix"], parent=True)
        if report["labeled_missing_fix"]
        else "_None — every labeled docs issue under an in-plan Feature carries the fix version._"
    )
    out.append(body)
    out.append("")

    out.append("## Docs in scope")
    out.append("")
    line = population_line(
        report,
        "labeled",
        "open labeled docs issues with the fix version",
        "must-have takes precedence when an issue carries both labels",
    )
    if line:
        out.append(line)
        out.append("")
    out.append("### Must-have")
    out.append("")
    body = (
        _issue_table(report["must_have"], parent=True)
        if report["must_have"]
        else "_No must-have docs issues for this release._"
    )
    out.append(body)
    out.append("")
    out.append("### Nice-to-have")
    out.append("")
    body = (
        _issue_table(report["nice_to_have"], parent=True)
        if report["nice_to_have"]
        else "_No nice-to-have docs issues for this release._"
    )
    out.append(body)
    out.append("")

    if report["caveats"]:
        out.append("## Caveats")
        out.append("")
        out.extend(f"- {c}" for c in report["caveats"])
        out.append("")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n")[0],
        epilog="Read-only. Version examples: 2.2 or 2.2.0 both target fix version 2.2.0.",
    )
    parser.add_argument("--release", required=True, help="RHDH release, e.g. 2.2")
    parser.add_argument("--json", action="store_true", help="Output the report as JSON")
    args = parser.parse_args(argv)

    acli = find_acli()
    if not acli:
        print(
            "acli not found on PATH; run /setup-rhdh-skills for the Jira route",
            file=sys.stderr,
        )
        return 1

    try:
        fix_version, candidate_label = normalize_release(args.release)
        report = build_report(
            args.release,
            fix_version,
            candidate_label,
            make_search(acli, DEFAULT_LIMIT),
            make_view_many(acli),
        )
    except (
        RuntimeError,
        ValueError,
        json.JSONDecodeError,
        subprocess.SubprocessError,
        OSError,
    ) as error:
        print(f"Jira read failed: {error}", file=sys.stderr)
        print("Invoke /rhdh-jira-api for the reads and say which sections stayed unverified.")
        return 1

    if args.json:
        json.dump(report, sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
