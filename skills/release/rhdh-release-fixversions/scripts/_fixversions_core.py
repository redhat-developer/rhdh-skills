"""Pure fix-version sync logic — no HTTP, no credentials."""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

_scripts_dir = Path(__file__).resolve().parent
if str(_scripts_dir) not in sys.path:
    sys.path.insert(0, str(_scripts_dir))

from _stream_versions import (  # noqa: E402
    expand_stream_name,
    is_major_release,
    parse_z_stream,
    y_stream_key,
)

PROJECTS = ("RHIDP", "RHDHPLAN", "RHDHBUGS")
SUPP_PROJECT = "RHDHSUPP"
DEFAULT_RECENT_DAYS = 365
CANONICAL_ORDER = PROJECTS
SYNC_FIELDS = ("description", "startDate", "releaseDate", "released", "archived")
LIFECYCLE_ARCHIVED = "archived"
LIFECYCLE_RELEASED = "released"
LIFECYCLE_UNRELEASED = "unreleased"
LIFECYCLE_VALUES = (LIFECYCLE_ARCHIVED, LIFECYCLE_RELEASED, LIFECYCLE_UNRELEASED)


def version_meta(version: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": version.get("name", ""),
        "description": version.get("description") or "",
        "startDate": version.get("startDate") or "",
        "releaseDate": version.get("releaseDate") or "",
        "released": bool(version.get("released")),
        "archived": bool(version.get("archived")),
    }


def lifecycle_from_meta(meta: dict[str, Any]) -> str:
    """Map version metadata to Jira's effective lifecycle state."""
    if meta.get("archived"):
        return LIFECYCLE_ARCHIVED
    if meta.get("released"):
        return LIFECYCLE_RELEASED
    return LIFECYCLE_UNRELEASED


def version_lifecycle(version: dict[str, Any]) -> str:
    return lifecycle_from_meta(version_meta(version))


def version_summary(version: dict[str, Any]) -> dict[str, Any]:
    """Compact read model for list/status output."""
    meta = version_meta(version)
    return {
        "id": version.get("id"),
        "name": meta["name"],
        "lifecycle": lifecycle_from_meta(meta),
        "released": meta["released"],
        "archived": meta["archived"],
        "startDate": meta["startDate"] or None,
        "releaseDate": meta["releaseDate"] or None,
        "description": meta["description"] or None,
    }


def project_version_view(
    current: dict[str, Any] | None,
    target_meta: dict[str, Any],
) -> dict[str, Any]:
    """Per-project presence, lifecycle, and sync against canonical metadata."""
    canonical_lifecycle = lifecycle_from_meta(target_meta)
    if current is None:
        return {
            "present": False,
            "lifecycle": None,
            "canonical_lifecycle": canonical_lifecycle,
            "sync": "missing",
        }
    current_meta = version_meta(current)
    lifecycle = lifecycle_from_meta(current_meta)
    sync = "ok" if current_meta == target_meta else "drift"
    view: dict[str, Any] = {
        "present": True,
        "id": current.get("id"),
        "lifecycle": lifecycle,
        "canonical_lifecycle": canonical_lifecycle,
        "lifecycle_matches": lifecycle == canonical_lifecycle,
        "sync": sync,
        "released": current_meta["released"],
        "archived": current_meta["archived"],
        "startDate": current_meta["startDate"] or None,
        "releaseDate": current_meta["releaseDate"] or None,
        "description": current_meta["description"] or None,
    }
    if sync == "drift":
        changed: list[str] = []
        from_fields: dict[str, Any] = {}
        to_fields: dict[str, Any] = {}
        for key in SYNC_FIELDS:
            left = current_meta.get(key)
            right = target_meta.get(key)
            if left != right:
                changed.append(key)
                from_fields[key] = left if left != "" else None
                to_fields[key] = right if right != "" else None
        view["changed_fields"] = changed
        view["from"] = from_fields
        view["to"] = to_fields
    return view


def index_by_name(versions: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {v["name"]: v for v in versions if v.get("name")}


def supp_sync_name(name: str) -> str | None:
    """RHDHSUPP stream version driven by this fix-version name.

    Only x.y.0 releases open a support stream: "2.1.0" -> "2.1",
    "1.9.7" -> None (z-stream releases never touch RHDHSUPP).
    """
    return y_stream_key(name) if is_major_release(name) else None


def stream_has_shipped(
    by_project: dict[str, dict[str, dict[str, Any]]],
    release_name: str,
) -> bool:
    """True once the stream has shipped: a patch exists or the .0 is released.

    Support cases only arrive after GA, so a mirror is created only then. A
    .0 that is archived without ever being released is a stream we are not
    doing, and an unreleased .0 with no patch is a future release — neither
    counts.
    """
    stream = y_stream_key(release_name)
    if stream is None:
        return False
    for project in PROJECTS:
        for name, version in by_project.get(project, {}).items():
            if name == release_name:
                if version.get("released"):
                    return True
                continue
            parsed = parse_z_stream(name)
            if parsed is not None and f"{parsed[0]}.{parsed[1]}" == stream and parsed[2] >= 1:
                return True
    return False


def shipped_stream_name(
    by_project: dict[str, dict[str, dict[str, Any]]],
    name: str,
) -> str | None:
    """RHDHSUPP stream version for this release, once the stream has shipped."""
    supp_name = supp_sync_name(name)
    if supp_name is None or not stream_has_shipped(by_project, name):
        return None
    return supp_name


def sync_fields(meta: dict[str, Any]) -> dict[str, Any]:
    """Metadata compared across projects — everything except the name."""
    return {key: meta.get(key) for key in SYNC_FIELDS}


def supp_version_view(
    current: dict[str, Any] | None,
    target_meta: dict[str, Any],
    *,
    supp_name: str,
    managed_name: str,
) -> dict[str, Any]:
    """RHDHSUPP view of one stream version against its x.y.0 canonical."""
    view = project_version_view(current, {**target_meta, "name": supp_name})
    view["mapped_from"] = managed_name
    return view


def supp_stream_operations(
    by_project: dict[str, dict[str, dict[str, Any]]],
    managed_name: str,
    target_meta: dict[str, Any],
    canonical_project: str | None,
) -> list[dict[str, Any]]:
    """Create/update the RHDHSUPP x.y mirror of an x.y.0 release.

    The mirror copies the canonical x.y.0 metadata with the name swapped to
    the stream name, but only once the stream has shipped (a patch version
    exists or the .0 is released). A plan that itself marks the .0 released
    (``ensure --released``) ships the mirror in the same plan. RHDHSUPP is
    never canonical and never pruned here.
    """
    supp_name = supp_sync_name(managed_name)
    if supp_name is None:
        return []
    shipped = stream_has_shipped(by_project, managed_name) or bool(target_meta.get("released"))
    if not shipped:
        return []
    supp_target = dict(target_meta)
    supp_target["name"] = supp_name
    current = by_project.get(SUPP_PROJECT, {}).get(supp_name)
    base: dict[str, Any] = {
        "project": SUPP_PROJECT,
        "name": supp_name,
        "mapped_from": managed_name,
        "canonical_project": canonical_project,
    }
    if current is None:
        return [{**base, "action": "create", "fields": supp_target}]
    current_fields = sync_fields(version_meta(current))
    target_fields = sync_fields(supp_target)
    if current_fields != target_fields:
        return [
            {
                **base,
                "action": "update",
                "version_id": current["id"],
                "from": current_fields,
                "to": target_fields,
            }
        ]
    return []


def supp_only_names(by_project: dict[str, dict[str, dict[str, Any]]]) -> list[str]:
    """RHDHSUPP versions whose stream has no managed fix version."""
    expected: set[str] = set()
    for project in PROJECTS:
        for name in by_project.get(project, {}):
            key = y_stream_key(name)
            if key is not None:
                expected.add(key)
    return sorted(set(by_project.get(SUPP_PROJECT, {})) - expected)


def orphan_names_from_diff(rows: list[dict[str, Any]]) -> list[str]:
    """Names present in exactly one managed project (RHDHSUPP never counts)."""
    return [
        row["name"]
        for row in rows
        if sum(1 for p in PROJECTS if row["projects"].get(p, {}).get("present")) == 1
    ]


def find_canonical(
    by_project: dict[str, dict[str, dict[str, Any]]],
    name: str,
) -> tuple[dict[str, Any] | None, str | None]:
    for project in CANONICAL_ORDER:
        version = by_project.get(project, {}).get(name)
        if version is not None:
            return version, project
    return None, None


def collect_names(by_project: dict[str, dict[str, dict[str, Any]]]) -> set[str]:
    names: set[str] = set()
    for versions in by_project.values():
        names.update(versions.keys())
    return names


def parse_iso_date(value: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def version_reference_date(version: dict[str, Any]) -> date | None:
    """Best available date for recency — release date, then start date."""
    meta = version_meta(version)
    for key in ("releaseDate", "startDate"):
        parsed = parse_iso_date(meta[key])
        if parsed is not None:
            return parsed
    return None


def is_version_recent(
    by_project: dict[str, dict[str, dict[str, Any]]],
    name: str,
    *,
    cutoff: date,
) -> bool:
    """True when any project copy is active or dated on/after cutoff.

    Unreleased versions are always recent — they are in-flight release work.
    Released or archived versions need a release/start date within the window;
    undated historical releases are treated as old noise.
    """
    copies = [
        by_project[project][name] for project in PROJECTS if name in by_project.get(project, {})
    ]
    if not copies:
        return False
    for version in copies:
        if version_lifecycle(version) == LIFECYCLE_UNRELEASED:
            return True
        ref_date = version_reference_date(version)
        if ref_date is not None and ref_date >= cutoff:
            return True
    return False


def filter_names_by_recency(
    by_project: dict[str, dict[str, dict[str, Any]]],
    names: set[str],
    *,
    within_days: int = DEFAULT_RECENT_DAYS,
    today: date | None = None,
) -> set[str]:
    today = today or date.today()
    cutoff = today - timedelta(days=within_days)
    return {name for name in names if is_version_recent(by_project, name, cutoff=cutoff)}


def filter_names_unreleased(
    by_project: dict[str, dict[str, dict[str, Any]]],
    names: set[str],
) -> set[str]:
    """Names with at least one in-scope copy still unreleased.

    Primary operating set for day-to-day sync: create missing peers, fix drift,
    and mark released. Fully released or archived streams are omitted unless the
    caller widens scope.
    """
    selected: set[str] = set()
    for name in names:
        for project in PROJECTS:
            version = by_project.get(project, {}).get(name)
            if version is not None and version_lifecycle(version) == LIFECYCLE_UNRELEASED:
                selected.add(name)
                break
    return selected


def versions_needing_release_docs(
    by_project: dict[str, dict[str, dict[str, Any]]],
    names: set[str],
) -> set[str]:
    """Versions whose canonical (or create-from-scratch) dates still need filling."""
    needing: set[str] = set()
    for name in names:
        ref, _ = find_canonical(by_project, name)
        if ref is None:
            needing.add(name)
            continue
        meta = version_meta(ref)
        if not meta.get("startDate") or not meta.get("releaseDate"):
            needing.add(name)
    return needing


def versions_needing_start_dates(
    by_project: dict[str, dict[str, dict[str, Any]]],
    names: set[str],
) -> set[str]:
    """Versions whose startDate a prior-release lookup could fill."""
    needing: set[str] = set()
    for name in names:
        ref, _ = find_canonical(by_project, name)
        if ref is None or not version_meta(ref).get("startDate"):
            needing.add(name)
    return needing


def summarize_operations(operations: list[dict[str, Any]]) -> dict[str, Any]:
    """Machine-readable plan counts for mutation-gate tables."""
    counts = {"create": 0, "update": 0, "delete": 0}
    versions: set[str] = set()
    orphans = 0
    for op in operations:
        action = op.get("action")
        if action in counts:
            counts[action] += 1
        if op.get("name"):
            versions.add(str(op["name"]))
        if op.get("orphan"):
            orphans += 1
    return {
        "create": counts["create"],
        "update": counts["update"],
        "delete": counts["delete"],
        "total": len(operations),
        "versions": sorted(versions),
        "orphan_operations": orphans,
    }


def collect_orphan_decisions(operations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduped orphan decisions for the human to confirm before apply."""
    decisions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for op in operations:
        if not op.get("orphan"):
            continue
        name = str(op.get("name") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        decision = op.get("decision") or "create_peers"
        if decision == "delete_orphan":
            message = (
                f"{name} exists only on {op.get('project')}; plan deletes that orphan "
                "(--prune). Prefer create_peers if the version should exist everywhere."
            )
        else:
            message = (
                f"{name} exists only on {op.get('canonical_project')}; plan creates "
                "missing peers. Pass --prune to delete the orphan instead."
            )
        decisions.append(
            {
                "name": name,
                "decision": decision,
                "canonical_project": op.get("canonical_project") or op.get("project"),
                "message": message,
            }
        )
    return decisions


def apply_release_doc_dates(
    meta: dict[str, Any],
    release_doc: dict[str, Any] | None,
    prior_release_doc: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Fill empty startDate/releaseDate from RHDHPLAN release Feature tables.

    releaseDate comes from this release's own Feature (GA Announce, then
    Go/No-Go). startDate comes from the prior release's Code Freeze.
    Explicit values already on meta win. Only non-TBD milestone cells apply.
    """
    out = dict(meta)
    sources: dict[str, str] = {}

    if release_doc and release_doc.get("milestones") and not out.get("releaseDate"):
        milestones = release_doc["milestones"]
        issue_key = release_doc.get("issue_key", "")
        for milestone in ("ga_announce", "go_no_go"):
            value = milestones.get(milestone)
            if value and value != "TBD":
                out["releaseDate"] = value
                sources["releaseDate"] = f"{issue_key} ({milestone.replace('_', ' ')})"
                break

    if prior_release_doc and prior_release_doc.get("milestones") and not out.get("startDate"):
        value = prior_release_doc["milestones"].get("code_freeze")
        if value and value != "TBD":
            out["startDate"] = value
            issue_key = prior_release_doc.get("issue_key", "")
            sources["startDate"] = f"{issue_key} (prior code freeze)"

    return out, sources


def prior_release_name(
    by_project: dict[str, dict[str, dict[str, Any]]],
    version: str,
) -> str | None:
    """The release immediately preceding this one.

    startDate comes from the prior release's code freeze. For a patch
    (x.y.z, z >= 1) the prior is the previous patch in the same stream, or
    the .0 for the first patch. For a stream release (x.y.0) the prior is
    the nearest preceding stream that is not abandoned — in flight or
    shipped, with or without its .0 present.
    """
    parsed = parse_z_stream(version)
    if parsed is None:
        return None
    major, minor, patch = parsed
    if patch > 0:
        best_patch = 0
        for project in PROJECTS:
            for name in by_project.get(project, {}):
                other = parse_z_stream(name)
                if other is None or other[0] != major or other[1] != minor:
                    continue
                if 0 < other[2] < patch and other[2] > best_patch:
                    best_patch = other[2]
        return f"{major}.{minor}.{best_patch}"
    live: set[tuple[int, int]] = set()
    for project in PROJECTS:
        for name, version_meta in by_project.get(project, {}).items():
            other = parse_z_stream(name)
            if other is None:
                continue
            key = (other[0], other[1])
            if key >= (major, minor):
                continue
            if version_meta.get("archived") and not version_meta.get("released"):
                continue  # abandoned version; the stream counts only via live versions
            live.add(key)
    if not live:
        return None
    best = max(live)
    return f"{best[0]}.{best[1]}.0"


def recent_filter_meta(
    *,
    within_days: int,
    today: date | None = None,
) -> dict[str, str]:
    today = today or date.today()
    cutoff = today - timedelta(days=within_days)
    return {
        "within_days": str(within_days),
        "cutoff_date": cutoff.isoformat(),
        "as_of": today.isoformat(),
    }


def compute_plan(
    by_project: dict[str, dict[str, dict[str, Any]]],
    *,
    prune: bool = False,
    only_names: set[str] | None = None,
    override_meta: dict[str, Any] | None = None,
    within_days: int = DEFAULT_RECENT_DAYS,
    all_versions: bool = False,
    include_released: bool = False,
    release_docs: dict[str, dict[str, Any]] | None = None,
    prior_release_docs: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return ordered create/update/delete operations to align projects.

    Default scope is unreleased versions only. Pass include_released for the
    recent window (unreleased plus recently dated GA), or all_versions for the
    full inventory. only_names always plans those versions.
    """
    names = collect_names(by_project)
    named = {expand_stream_name(name) for name in (only_names or ())}
    if named:
        names = named
    elif all_versions:
        pass
    elif include_released:
        names = filter_names_by_recency(by_project, names, within_days=within_days)
    else:
        names = filter_names_unreleased(by_project, names)

    operations: list[dict[str, Any]] = []
    docs = release_docs or {}
    prior_docs = prior_release_docs or {}

    def _finalize_target(
        meta: dict[str, Any], version_name: str
    ) -> tuple[dict[str, Any], dict[str, str]]:
        finalized, sources = apply_release_doc_dates(
            meta,
            docs.get(version_name),
            prior_docs.get(version_name),
        )
        finalized["name"] = version_name
        return finalized, sources

    def _append_fields(operation: dict[str, Any], sources: dict[str, str]) -> dict[str, Any]:
        if sources:
            operation["date_sources"] = sources
        return operation

    for name in sorted(names):
        ref, ref_project = find_canonical(by_project, name)
        if ref is None:
            if not named:
                continue
            target_meta = {
                "name": name,
                "description": "",
                "startDate": "",
                "releaseDate": "",
                "released": False,
                "archived": False,
            }
            if override_meta:
                target_meta.update(override_meta)
            target_meta, date_sources = _finalize_target(target_meta, name)
            ref_project = None
            for project in PROJECTS:
                operations.append(
                    _append_fields(
                        {
                            "action": "create",
                            "project": project,
                            "name": name,
                            "canonical_project": ref_project,
                            "fields": target_meta,
                        },
                        date_sources,
                    )
                )
            operations.extend(supp_stream_operations(by_project, name, target_meta, None))
            continue

        target_meta = version_meta(ref)
        if override_meta:
            target_meta.update(override_meta)
        target_meta, date_sources = _finalize_target(target_meta, name)

        present_projects = [p for p in PROJECTS if name in by_project.get(p, {})]
        is_orphan = len(present_projects) == 1
        if is_orphan and prune:
            lone = present_projects[0]
            operations.append(
                {
                    "action": "delete",
                    "project": lone,
                    "name": name,
                    "version_id": by_project[lone][name]["id"],
                    "canonical_project": ref_project,
                    "orphan": True,
                    "decision": "delete_orphan",
                    "reason": "orphan (only one project holds this version)",
                }
            )
            continue

        for project in PROJECTS:
            current = by_project.get(project, {}).get(name)
            if current is None:
                create_op: dict[str, Any] = {
                    "action": "create",
                    "project": project,
                    "name": name,
                    "canonical_project": ref_project,
                    "fields": target_meta,
                }
                if is_orphan:
                    create_op["orphan"] = True
                    create_op["decision"] = "create_peers"
                    create_op["reason"] = "orphan (only one project holds this version)"
                operations.append(_append_fields(create_op, date_sources))
                continue
            current_meta = version_meta(current)
            if current_meta != target_meta:
                operations.append(
                    _append_fields(
                        {
                            "action": "update",
                            "project": project,
                            "name": name,
                            "version_id": current["id"],
                            "canonical_project": ref_project,
                            "from": current_meta,
                            "to": target_meta,
                        },
                        date_sources,
                    )
                )

        operations.extend(supp_stream_operations(by_project, name, target_meta, ref_project))

    return operations


def diff_report(
    by_project: dict[str, dict[str, dict[str, Any]]],
    *,
    names: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Summarize drift and per-project lifecycle per version name."""
    rows: list[dict[str, Any]] = []
    selected = names if names is not None else collect_names(by_project)
    for name in sorted(selected):
        ref, ref_project = find_canonical(by_project, name)
        if ref is None:
            continue
        target = version_meta(ref)
        canonical_lifecycle = lifecycle_from_meta(target)
        projects: dict[str, dict[str, Any]] = {}
        in_sync = True
        lifecycle_aligned = True
        for project in PROJECTS:
            view = project_version_view(by_project.get(project, {}).get(name), target)
            projects[project] = view
            if view["sync"] != "ok":
                in_sync = False
            if view["present"] and not view["lifecycle_matches"]:
                lifecycle_aligned = False
        supp_name = shipped_stream_name(by_project, name)
        if supp_name is not None:
            view = supp_version_view(
                by_project.get(SUPP_PROJECT, {}).get(supp_name),
                target,
                supp_name=supp_name,
                managed_name=name,
            )
            projects[SUPP_PROJECT] = view
            if view["sync"] != "ok":
                in_sync = False
            if view["present"] and not view["lifecycle_matches"]:
                lifecycle_aligned = False
        rows.append(
            {
                "name": name,
                "canonical_project": ref_project,
                "canonical_lifecycle": canonical_lifecycle,
                "projects": projects,
                "in_sync": in_sync,
                "lifecycle_aligned": lifecycle_aligned,
            }
        )
    return rows


def status_report(
    by_project: dict[str, dict[str, dict[str, Any]]],
    name: str,
) -> dict[str, Any]:
    """Cross-project lifecycle and sync for one fix version name.

    Bare stream names ("2.1") address the stream release ("2.1.0").
    """
    name = expand_stream_name(name)
    ref, ref_project = find_canonical(by_project, name)
    if ref is None:
        payload: dict[str, Any] = {
            "name": name,
            "found": False,
            "projects": {
                project: {
                    "present": False,
                    "lifecycle": None,
                }
                for project in PROJECTS
            },
        }
        supp_name = supp_sync_name(name)
        if supp_name is not None:
            current = by_project.get(SUPP_PROJECT, {}).get(supp_name)
            # Same location as the found path — consumers read projects[SUPP].
            payload["projects"][SUPP_PROJECT] = {
                "present": current is not None,
                "lifecycle": version_lifecycle(current) if current is not None else None,
                "name": supp_name,
                "mapped_from": name,
            }
        return payload
    target = version_meta(ref)
    projects = {
        project: project_version_view(by_project.get(project, {}).get(name), target)
        for project in PROJECTS
    }
    supp_name = shipped_stream_name(by_project, name)
    if supp_name is not None:
        projects[SUPP_PROJECT] = supp_version_view(
            by_project.get(SUPP_PROJECT, {}).get(supp_name),
            target,
            supp_name=supp_name,
            managed_name=name,
        )
    return {
        "name": name,
        "found": True,
        "canonical_project": ref_project,
        "canonical_lifecycle": lifecycle_from_meta(target),
        "projects": projects,
        "in_sync": all(view["sync"] == "ok" for view in projects.values()),
        "lifecycle_aligned": all(
            view["lifecycle_matches"] for view in projects.values() if view["present"]
        ),
    }


def count_by_lifecycle(versions: dict[str, dict[str, Any]]) -> dict[str, int]:
    counts = {state: 0 for state in LIFECYCLE_VALUES}
    for version in versions.values():
        counts[version_lifecycle(version)] += 1
    return counts


def next_z_stream_follow_up(
    by_project: dict[str, dict[str, dict[str, Any]]],
    current_version: str,
    *,
    next_version: str | None,
    stream_lifecycle: dict[str, Any] | None,
    next_release_feature: dict[str, Any] | None,
    release_feature_summary: str,
) -> dict[str, Any] | None:
    """When closing a z-stream GA, suggest creating the next patch stream artifacts."""
    if next_version is None:
        return None

    stream = stream_lifecycle or {}
    support_continues = stream.get("supported")
    next_fix_versions = status_report(by_project, next_version)
    next_fix_exists = next_fix_versions["found"]
    next_feature_exists = bool(next_release_feature and next_release_feature.get("issue_key"))

    needs_fix_version = not next_fix_exists or not all(
        next_fix_versions["projects"][project]["present"] for project in PROJECTS
    )
    needs_release_feature = not next_feature_exists

    prompt_user = support_continues is True and (needs_fix_version or needs_release_feature)

    suggested_actions: list[dict[str, str]] = []
    if needs_fix_version:
        suggested_actions.append(
            {
                "artifact": "fix_version",
                "command": (
                    f"uv run scripts/fixversions.py ensure {next_version} --json "
                    "(then plan/apply through /mutation-gate)"
                ),
                "reason": "Engineering needs the fix version to assign incoming issues immediately",
            }
        )
    if needs_release_feature:
        suggested_actions.append(
            {
                "artifact": "release_feature",
                "skill": "/rhdh-jira-create",
                "summary": release_feature_summary,
                "project": "RHDHPLAN",
                "issue_type": "Feature",
                "component": "Release",
                "reason": "Release managers track milestones on the RHDHPLAN release Feature",
            }
        )

    prompt_message: str | None = None
    if prompt_user:
        missing = []
        if needs_fix_version:
            missing.append(f"fix version {next_version}")
        if needs_release_feature:
            missing.append(f"release Feature ({release_feature_summary})")
        prompt_message = (
            f"RHDH {stream.get('stream', '')} is still supported. "
            f"Create {' and '.join(missing)} now so engineering can assign issues "
            f"to {next_version} as they come up?"
        )

    return {
        "current_version": current_version,
        "next_version": next_version,
        "stream": stream.get("stream"),
        "stream_support": stream,
        "support_continues": support_continues,
        "next_fix_version": {
            "exists": next_fix_exists,
            "present_everywhere": next_fix_exists
            and all(next_fix_versions["projects"][project]["present"] for project in PROJECTS),
            "status": next_fix_versions,
        },
        "next_release_feature": next_release_feature or {"found": False},
        "needs_fix_version": needs_fix_version,
        "needs_release_feature": needs_release_feature,
        "prompt_user": prompt_user,
        "prompt_message": prompt_message,
        "suggested_actions": suggested_actions,
    }


def close_out_report(
    by_project: dict[str, dict[str, dict[str, Any]]],
    version: str,
    release_feature: dict[str, Any] | None,
    *,
    next_z_stream: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Check fix versions are released before closing the RHDHPLAN release Feature.

    Bare stream names ("2.1") address the stream release ("2.1.0").
    """
    version = expand_stream_name(version)
    fix_versions = status_report(by_project, version)
    blockers: list[str] = []
    warnings: list[str] = []

    if release_feature is None or not release_feature.get("issue_key"):
        warnings.append("No RHDHPLAN release Feature matched this version")
    elif release_feature.get("is_closed"):
        warnings.append(
            "Release Feature "
            f"{release_feature['issue_key']} is already "
            f"{release_feature.get('status', 'closed')}"
        )

    if not fix_versions["found"]:
        blockers.append("Fix version absent from RHIDP, RHDHPLAN, and RHDHBUGS")
    else:
        for project in PROJECTS:
            view = fix_versions["projects"][project]
            if not view["present"]:
                blockers.append(f"{project}: fix version missing")
            elif view["lifecycle"] != LIFECYCLE_RELEASED:
                blockers.append(
                    f"{project}: fix version is {view['lifecycle']} "
                    "(must be released before closing the release Feature)"
                )
        if not fix_versions["in_sync"]:
            warnings.append("Fix version metadata drifts across projects (run diff)")
        if not fix_versions["lifecycle_aligned"]:
            warnings.append("Fix version lifecycle differs across projects")

    fix_versions_released = fix_versions["found"] and all(
        fix_versions["projects"][project]["present"]
        and fix_versions["projects"][project]["lifecycle"] == LIFECYCLE_RELEASED
        for project in PROJECTS
    )

    supp_name = shipped_stream_name(by_project, version)
    supp_stream: dict[str, Any] | None = None
    if supp_name is not None:
        current = by_project.get(SUPP_PROJECT, {}).get(supp_name)
        supp_view = fix_versions["projects"].get(SUPP_PROJECT)
        supp_stream = {
            "project": SUPP_PROJECT,
            "name": supp_name,
            "present": current is not None,
            "lifecycle": version_lifecycle(current) if current is not None else None,
            "sync": supp_view.get("sync") if supp_view is not None else None,
        }
        if current is None:
            warnings.append(
                f"RHDHSUPP: stream version {supp_name} missing "
                f"(informational; create it via ensure {version})"
            )
        elif supp_view is not None and supp_view.get("sync") == "drift":
            warnings.append(
                f"RHDHSUPP: stream version {supp_name} drifts from canonical (run diff)"
            )

    suggested: str | None = None
    if not fix_versions_released:
        suggested = (
            f"uv run scripts/fixversions.py ensure {version} --released --json "
            "(add --release-date YYYY-MM-DD when GA date is known; then plan/apply)"
        )

    result: dict[str, Any] = {
        "version": version,
        "release_feature": release_feature or {"found": False},
        "fix_versions": fix_versions,
        "fix_versions_released": fix_versions_released,
        "ready_to_close_release_feature": fix_versions_released,
        "ok": fix_versions_released,
        "blockers": blockers,
        "warnings": warnings,
        "suggested_command": suggested,
    }
    if supp_stream is not None:
        result["supp_stream"] = supp_stream
    if next_z_stream is not None:
        result["next_z_stream"] = next_z_stream
        if next_z_stream.get("prompt_user"):
            result["prompt_user"] = True
            result["prompt_message"] = next_z_stream.get("prompt_message")
    return result
