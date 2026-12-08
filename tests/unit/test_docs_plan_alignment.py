"""Unit tests for the rhdh-docs-plan-alignment script."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = PROJECT_ROOT / "skills" / "release" / "rhdh-docs-plan-alignment" / "scripts"

spec = importlib.util.spec_from_file_location("alignment", _SCRIPT / "alignment.py")
assert spec and spec.loader
alignment = importlib.util.module_from_spec(spec)
sys.modules["alignment"] = alignment
spec.loader.exec_module(alignment)

DOCS_TEAM_ID = "docs-team-id-123"
COPE_TEAM_ID = "cope-team-id-456"


def issue(
    key: str,
    *,
    summary: str = "",
    priority: str = "",
    status: str = "To Do",
    itype: str = "Story",
    project: str = "RHIDP",
    labels: list[str] | None = None,
    components: list[str] | None = None,
    fix_versions: list[str] | None = None,
    team: tuple[str, str] | None = None,
    parent: str = "",
    parent_link: str = "",
    resolution: str = "",
) -> dict:
    """Build an issue shaped like an acli view payload."""
    fields: dict = {
        "summary": summary or key,
        "status": {"name": status},
        "priority": {"name": priority} if priority else None,
        "issuetype": {"name": itype},
        "project": {"key": project},
        "labels": labels or [],
        "components": [{"name": c} for c in (components or [])],
        "fixVersions": [{"name": v} for v in (fix_versions or [])],
        "customfield_10001": ({"id": team[0], "name": team[1]} if team else None),
        "resolution": ({"name": resolution} if resolution else None),
    }
    if parent:
        fields["parent"] = {"key": parent}
    if parent_link:
        fields["customfield_10018"] = parent_link
    return {"key": key, "fields": fields}


DOCS = (DOCS_TEAM_ID, "RHDH Documentation")
COPE = (COPE_TEAM_ID, "RHDH Cope")


def basic(issue: dict) -> dict:
    """Strip the fields acli search leaves out and only view returns.

    Real acli search cannot return team, parent, parent link, fix versions,
    or components — popping them here enforces that contract, so a regression
    reading them from a search payload fails the tests instead of failing
    live.
    """
    fields = dict(issue["fields"])
    for field in ("customfield_10001", "customfield_10018", "parent", "fixVersions", "components"):
        fields.pop(field, None)
    return {"key": issue["key"], "fields": fields}


class FakeJira:
    """search/view double evaluating the script's JQL against the issue set.

    Every clause the script emits must be understood here; an unknown clause
    raises so a JQL change cannot pass silently.
    """

    def __init__(self, issues: list[dict]):
        self.by_key = {i["key"]: i for i in issues}
        self.queries: list[str] = []

    # -- JQL evaluation ----------------------------------------------------

    def _matches(self, issue: dict, jql: str) -> bool:
        return all(self._match_clause(issue, clause) for clause in jql.split(" AND "))

    def _match_clause(self, issue: dict, clause: str) -> bool:
        clause = clause.strip()
        if clause.startswith("(") and clause.endswith(")"):
            clause = clause[1:-1].strip()
        if " OR " in clause:
            parts = clause.split(" OR ")
            return any(self._match_clause(issue, part.strip()) for part in parts)
        f = issue["fields"]
        labels = f.get("labels") or []
        fix_versions = [v["name"] for v in f.get("fixVersions") or []]
        team = f.get("customfield_10001")
        keys = lambda c: set(re.findall(r"[A-Z]+-\d+", c))  # noqa: E731

        if clause == "project = RHDHPLAN":
            return f["project"]["key"] == "RHDHPLAN"
        if clause == "issuetype = Feature":
            return f["issuetype"]["name"] == "Feature"
        if clause == 'fixVersion = "2.2.0"':
            return "2.2.0" in fix_versions
        if clause == 'component = "Documentation"':
            return any(c["name"] == "Documentation" for c in f.get("components") or [])
        if clause == 'labels = "rhdh-2.2-candidate"':
            return "rhdh-2.2-candidate" in labels
        if clause == 'labels in ("must-have", "nice-to-have")':
            return bool({"must-have", "nice-to-have"} & set(labels))
        if clause == f'Team[Team] = "{DOCS_TEAM_ID}"':
            return bool(team) and team["id"] == DOCS_TEAM_ID
        if clause == f'Team[Team] = "{COPE_TEAM_ID}"':
            return bool(team) and team["id"] == COPE_TEAM_ID
        if clause == "Team[Team] is EMPTY":
            return not team
        if clause == "Team[Team] is not EMPTY":
            return bool(team)
        if clause == "resolution is EMPTY":
            return not f.get("resolution")
        if clause.startswith("issuekey in ("):
            return issue["key"] in keys(clause)
        if clause.startswith("parent in ("):
            return f.get("parent", {}).get("key") in keys(clause)
        if clause.startswith("'Parent Link' in ("):
            return f.get("customfield_10018") in keys(clause)
        raise ValueError(f"FakeJira cannot evaluate clause: {clause!r}")

    # -- acli surface -------------------------------------------------------

    def search(self, jql: str) -> list[dict]:
        self.queries.append(jql)
        return [basic(i) for i in self.by_key.values() if self._matches(i, jql)]

    def view_many(self, keys: list[str]) -> dict:
        return {key: self.by_key.get(key) for key in keys}


def fixture() -> FakeJira:
    """One release with every gap category represented.

    - RHDHPLAN-1: doc-impacted, docs epic labeled must-have -> scoped.
    - RHDHPLAN-2: doc-impacted, unlabeled docs epic -> engaged_unlabeled.
    - RHDHPLAN-3: doc-impacted, no docs work -> unscoped.
    - RHDHPLAN-10: docs-team candidate without fix version -> stuck.
    - RHDHPLAN-11: eng-team candidate without fix version -> ignored.
    - RHIDP-90: doc epic under RHDHPLAN-1, labeled must-have.
    - RHIDP-100: must-have story under the doc epic -> in scope.
    - RHIDP-101: nice-to-have story under the doc epic -> in scope.
    - RHIDP-102: must-have under RHDHPLAN-99 (not in plan) -> orphan.
    - RHIDP-103: must-have under RHDHPLAN-1 without fix version -> missing fix.
    - RHIDP-97: unteamed epic under RHDHPLAN-3 -> unattributed child.
    - RHIDP-98: eng sub-task -> skipped by the walk.
    - RHDHPLAN-12 / RHIDP-96 / RHIDP-104 / RHIDP-105: resolved issues ->
      excluded everywhere, but RHIDP-96 still proves feature two was engaged.
    - RHDHPLAN-4 + RHIDP-99: open feature whose only docs work is done ->
      not a gap.
    """
    return FakeJira(
        [
            issue(
                "RHDHPLAN-1",
                summary="Feature one",
                priority="Major",
                status="In Progress",
                itype="Feature",
                project="RHDHPLAN",
                components=["Documentation"],
                fix_versions=["2.2.0"],
            ),
            issue(
                "RHDHPLAN-2",
                summary="Feature two",
                priority="Blocker",
                status="In Progress",
                itype="Feature",
                project="RHDHPLAN",
                components=["Documentation"],
                fix_versions=["2.2.0"],
            ),
            issue(
                "RHDHPLAN-3",
                summary="Feature three",
                priority="Minor",
                status="To Do",
                itype="Feature",
                project="RHDHPLAN",
                components=["Documentation"],
                fix_versions=["2.2.0"],
            ),
            # Resolved-and-dropped feature: excluded from the report.
            issue(
                "RHDHPLAN-12",
                summary="Dropped feature",
                status="Closed",
                itype="Feature",
                project="RHDHPLAN",
                components=["Documentation"],
                fix_versions=["2.2.0"],
                resolution="Obsolete",
            ),
            # Open feature whose only docs work is done: engaged, nothing
            # open to scope, so it is not a gap.
            issue(
                "RHDHPLAN-4",
                summary="Feature four",
                itype="Feature",
                project="RHDHPLAN",
                components=["Documentation"],
                fix_versions=["2.2.0"],
            ),
            issue(
                "RHIDP-99",
                summary="Done unlabeled docs epic for feature four",
                status="Done",
                itype="Epic",
                team=DOCS,
                parent_link="RHDHPLAN-4",
                resolution="Done",
            ),
            issue(
                "RHDHPLAN-10",
                summary="Docs-owned feature request",
                itype="Feature",
                project="RHDHPLAN",
                labels=["rhdh-2.2-candidate"],
                team=DOCS,
            ),
            issue(
                "RHDHPLAN-11",
                summary="Eng-owned feature request",
                itype="Feature",
                project="RHDHPLAN",
                labels=["rhdh-2.2-candidate"],
                team=COPE,
            ),
            issue(
                "RHIDP-90",
                summary="Doc epic for feature one",
                priority="Major",
                itype="Epic",
                team=DOCS,
                labels=["must-have"],
                parent_link="RHDHPLAN-1",
                fix_versions=["2.2.0"],
            ),
            issue(
                "RHIDP-100",
                summary="Doc story for feature one",
                priority="Normal",
                team=DOCS,
                labels=["must-have"],
                parent="RHIDP-90",
                fix_versions=["2.2.0"],
            ),
            issue(
                "RHIDP-101",
                summary="Nice-to-have docs story",
                team=DOCS,
                labels=["nice-to-have"],
                parent="RHIDP-90",
                fix_versions=["2.2.0"],
            ),
            issue(
                "RHIDP-95",
                summary="Unlabeled docs epic for feature two",
                priority="Critical",
                itype="Epic",
                team=DOCS,
                parent_link="RHDHPLAN-2",
            ),
            # Resolved unlabeled docs epic under the same feature: engagement
            # evidence, but not listed and not a scoping gap.
            issue(
                "RHIDP-96",
                summary="Done unlabeled docs epic for feature two",
                status="Done",
                itype="Epic",
                team=DOCS,
                parent_link="RHDHPLAN-2",
                resolution="Done",
            ),
            issue(
                "RHIDP-102",
                summary="Orphan docs story",
                priority="Critical",
                team=DOCS,
                labels=["must-have"],
                parent_link="RHDHPLAN-99",
                fix_versions=["2.2.0"],
            ),
            issue(
                "RHDHPLAN-99",
                summary="Descoped feature",
                itype="Feature",
                project="RHDHPLAN",
            ),
            issue(
                "RHIDP-103",
                summary="Labeled but uncommitted docs story",
                team=DOCS,
                labels=["must-have"],
                parent_link="RHDHPLAN-1",
            ),
            # Resolved labeled docs issues: excluded from missing-fix and
            # from the in-scope lists.
            issue(
                "RHIDP-104",
                summary="Done labeled docs story without fix version",
                status="Done",
                team=DOCS,
                labels=["must-have"],
                parent_link="RHDHPLAN-1",
                resolution="Done",
            ),
            issue(
                "RHIDP-105",
                summary="Done labeled docs story with fix version",
                status="Done",
                team=DOCS,
                labels=["must-have"],
                parent="RHIDP-90",
                fix_versions=["2.2.0"],
                resolution="Done",
            ),
            issue(
                "RHIDP-97",
                summary="Epic with no team",
                itype="Epic",
                parent_link="RHDHPLAN-3",
            ),
            issue(
                "RHIDP-98",
                summary="Eng sub-task",
                itype="Sub-task",
                team=COPE,
                parent="RHIDP-97",
            ),
        ]
    )


def build(fake: FakeJira) -> dict:
    return alignment.build_report("2.2", "2.2.0", "rhdh-2.2-candidate", fake.search, fake.view_many)


class TestNormalizeRelease:
    def test_two_part_release_gets_zero_patch(self):
        assert alignment.normalize_release("2.2") == ("2.2.0", "rhdh-2.2-candidate")

    def test_three_part_release_passes_through(self):
        assert alignment.normalize_release("1.10.0") == ("1.10.0", "rhdh-1.10-candidate")

    def test_jql_metacharacters_are_rejected(self):
        for bad in ('2.2" OR project = RHIDP', "2.2 AND 1=1", "x.y", "2..2", ""):
            with pytest.raises(ValueError, match="digits and dots"):
                alignment.normalize_release(bad)


class TestPriority:
    def test_rank_orders_severity_with_unset_last(self):
        assert alignment.priority_rank("Blocker") < alignment.priority_rank("Critical")
        assert alignment.priority_rank("Minor") < alignment.priority_rank("")
        assert alignment.priority_rank("") == alignment.priority_rank("whatever")

    def test_unset_priority_displays_as_undefined(self):
        assert alignment.display_priority("") == "Undefined"
        assert alignment.display_priority(" Major ") == "Major"


class TestClassification:
    def test_every_gap_category_lands_in_its_section(self):
        report = build(fixture())

        assert [r["key"] for r in report["unscoped"]] == ["RHDHPLAN-3"]
        assert [g["feature"]["key"] for g in report["engaged_unlabeled"]] == ["RHDHPLAN-2"]
        assert [r["key"] for r in report["engaged_unlabeled"][0]["docs_issues"]] == ["RHIDP-95"]
        assert [r["key"] for r in report["stuck_candidates"]] == ["RHDHPLAN-10"]
        assert [r["key"] for r in report["orphans"]] == ["RHIDP-102"]
        assert [r["key"] for r in report["labeled_missing_fix"]] == ["RHIDP-103"]
        assert [r["key"] for r in report["must_have"]] == ["RHIDP-90", "RHIDP-100"]
        assert [r["key"] for r in report["nice_to_have"]] == ["RHIDP-101"]

    def test_rows_carry_priority_status_and_parent_feature(self):
        report = build(fixture())

        orphan = report["orphans"][0]
        assert orphan["priority"] == "Critical"
        assert orphan["status"] == "To Do"
        assert orphan["parent_feature"] == "RHDHPLAN-99"
        assert orphan["parent_summary"] == "Descoped feature"  # from the root walk
        assert orphan["url"] == f"{alignment.JIRA_BROWSE}RHIDP-102"
        assert orphan["fix_versions"] == ["2.2.0"]  # guaranteed by the query

    def test_parent_summaries_come_from_the_plan_query(self):
        report = build(fixture())
        must = {r["key"]: r for r in report["must_have"]}
        assert must["RHIDP-100"]["parent_feature"] == "RHDHPLAN-1"
        assert must["RHIDP-100"]["parent_summary"] == "Feature one"

    def test_eng_team_candidates_are_not_a_backstop_signal(self):
        report = build(fixture())
        assert "RHDHPLAN-11" not in [r["key"] for r in report["stuck_candidates"]]

    def test_both_labels_group_under_must_have(self):
        fake = fixture()
        fake.by_key["RHIDP-100"]["fields"]["labels"] = ["must-have", "nice-to-have"]
        report = build(fake)

        assert "RHIDP-100" in [r["key"] for r in report["must_have"]]
        assert "RHIDP-100" not in [r["key"] for r in report["nice_to_have"]]

    def test_unlabeled_section_lists_docs_issues_with_priority(self):
        report = build(fixture())
        docs_issue = report["engaged_unlabeled"][0]["docs_issues"][0]
        assert docs_issue["key"] == "RHIDP-95"
        assert docs_issue["priority"] == "Critical"
        assert docs_issue["parent_feature"] == "RHDHPLAN-2"

    def test_unscoped_feature_names_its_unattributed_children(self):
        report = build(fixture())
        unscoped = {r["key"]: r for r in report["unscoped"]}
        assert unscoped["RHDHPLAN-3"]["unattributed_children"] == ["RHIDP-97"]
        # The engaged feature's row never carries the key.
        assert "unattributed_children" not in report["engaged_unlabeled"][0]["feature"]

    def test_team_id_is_resolved_at_runtime_not_hardcoded(self):
        report = build(fixture())
        assert report["docs_team_id"] == DOCS_TEAM_ID
        assert any(f'Team[Team] = "{DOCS_TEAM_ID}"' in q for q in report["queries"])

    def test_no_query_runs_once_per_issue(self):
        """A set comprehension inside a list-comprehension `if` once reran the
        component query once per Feature — 12 silent minutes live. Pin both
        the per-query counts and a total ceiling."""
        report = build(fixture())
        component = [q for q in report["queries"] if "component" in q]
        assert len(component) == 1
        assert len(report["queries"]) <= 30


class TestWalkEfficiency:
    def test_sub_tasks_are_skipped_without_a_view(self):
        fake = fixture()
        viewed: list[str] = []

        def tracking_view_many(keys: list[str]) -> dict:
            viewed.extend(keys)
            return fake.view_many(keys)

        alignment.build_report(
            "2.2", "2.2.0", "rhdh-2.2-candidate", fake.search, tracking_view_many
        )
        assert "RHIDP-98" not in viewed

    def test_subtree_issues_are_classified_by_jql_not_views(self):
        """The expensive population — every walked subtree issue — is never
        viewed; only the bootstrap sample, the missing-fix and stuck
        subsets, and orphan root walks reach acli view."""
        fake = fixture()
        viewed: list[str] = []

        def tracking_view_many(keys: list[str]) -> dict:
            viewed.extend(keys)
            return fake.view_many(keys)

        alignment.build_report(
            "2.2", "2.2.0", "rhdh-2.2-candidate", fake.search, tracking_view_many
        )
        # Unlabeled walk issues are classified purely in JQL.
        assert "RHIDP-95" not in viewed
        assert "RHIDP-97" not in viewed
        # The subsets that legitimately need fields JQL cannot return.
        assert set(viewed) >= {"RHIDP-103", "RHDHPLAN-10"}


class TestWalkBoundaries:
    """The walk's structural edges: chunking, and the depth cap."""

    def test_frontiers_chunk_at_forty_keys(self):
        children = [
            issue(f"RHIDP-{2000 + n}", itype="Task", parent="RHDHPLAN-1") for n in range(45)
        ]
        queries: list[str] = []

        def search(jql: str) -> list[dict]:
            queries.append(jql)
            keys = set(re.findall(r"[A-Z]+-\d+", jql))
            return [c for c in children if c["fields"]["parent"]["key"] in keys]

        found, capped = alignment.feature_subtree("RHDHPLAN-1", search)
        assert len(found) == 45
        assert not capped
        # One level-1 query, then the 45-key frontier split into two chunks.
        walk_queries = [q for q in queries if "parent in" in q]
        assert len(walk_queries) == 3
        chunked = walk_queries[1:]
        seen = {k for q in chunked for k in re.findall(r"RHIDP-\d+", q)}
        assert sorted(seen) == sorted(c["key"] for c in children)  # partition, no loss

    def test_classification_chunks_at_hundred_keys(self):
        keys = [f"RHIDP-{3000 + n}" for n in range(250)]
        queries: list[str] = []

        def search(jql: str) -> list[dict]:
            queries.append(jql)
            in_chunk = [k for k in keys if k in jql]
            return [{"key": k} for k in in_chunk[:1]]

        matched = alignment.matching_keys(keys, 'Team[Team] = "x"', search)
        assert len(matched) == 3  # one match per chunk
        assert len(queries) == 3

    def test_depth_cap_is_reported_not_swallowed(self):
        # A chain seven issues deep under one Feature.
        chain = {"RHDHPLAN-1": [issue("RHIDP-4001", itype="Task")]}
        for n in range(2, 8):
            chain[f"RHIDP-400{n - 1}"] = [issue(f"RHIDP-400{n}", itype="Task")]

        def search(jql: str) -> list[dict]:
            found = []
            for parent, kids in chain.items():
                if parent in jql:
                    found.extend(basic(k) for k in kids)
            return found

        found, capped = alignment.feature_subtree("RHDHPLAN-1", search)
        # MAX_DEPTH levels below the Feature are walked, the rest are cut.
        assert len(found) == alignment.MAX_DEPTH
        assert capped


class TestResolutionFiltering:
    """Resolved and dropped issues are excluded; completed docs work still
    counts as engagement."""

    def test_resolved_feature_is_not_reported(self):
        report = build(fixture())
        assert "RHDHPLAN-12" not in [r["key"] for r in report["unscoped"]]

    def test_resolved_docs_work_proves_engagement_but_lists_open_only(self):
        report = build(fixture())
        group = report["engaged_unlabeled"][0]
        assert group["feature"]["key"] == "RHDHPLAN-2"
        assert [r["key"] for r in group["docs_issues"]] == ["RHIDP-95"]

    def test_feature_with_only_done_docs_work_is_not_a_gap(self):
        report = build(fixture())
        flagged = {r["key"] for r in report["unscoped"]}
        flagged |= {g["feature"]["key"] for g in report["engaged_unlabeled"]}
        assert "RHDHPLAN-4" not in flagged

    def test_resolved_labeled_issues_leave_missing_fix_and_scope(self):
        report = build(fixture())
        assert "RHIDP-104" not in [r["key"] for r in report["labeled_missing_fix"]]
        assert "RHIDP-105" not in [r["key"] for r in report["must_have"]]


class TestMarkdown:
    def test_renders_sections_links_and_parents(self):
        markdown = alignment.render_markdown(build(fixture()))

        assert "Docs plan alignment" in markdown
        assert f"[RHDHPLAN-3]({alignment.JIRA_BROWSE}RHDHPLAN-3)" in markdown
        assert f"[RHIDP-102]({alignment.JIRA_BROWSE}RHIDP-102)" in markdown
        assert "[RHDHPLAN-99]" in markdown
        assert "Undefined" in markdown  # RHDHPLAN-10 has no priority set
        assert "RHIDP-97" in markdown  # unattributed child is named, not dropped
        assert "Must-have" in markdown
        assert "Nice-to-have" in markdown

    def test_parent_column_sits_after_summary_and_carries_its_own(self):
        markdown = alignment.render_markdown(build(fixture()))
        header = "| Issue | Type | Priority | Status | Summary | Parent feature |"
        assert header in markdown
        # The orphan's parent cell names the descoped feature's summary.
        assert f"[RHDHPLAN-99]({alignment.JIRA_BROWSE}RHDHPLAN-99) — Descoped feature" in markdown

    def test_carries_caveats_into_the_answer(self):
        report = build(fixture())
        report["caveats"] = ["at least one query returned the 1000-issue limit"]
        assert "Caveats" in alignment.render_markdown(report)

    def test_every_section_links_its_population_jql(self):
        report = build(fixture())
        markdown = alignment.render_markdown(report)

        assert "https://redhat.atlassian.net/issues/?jql=" in markdown
        # One Population line per section that has a source query.
        assert markdown.count("Population:") >= 6
        # The links re-run the real queries, URL-encoded.
        for source in ("in_plan", "doc_impacted", "labeled", "candidates"):
            assert source in report["sources"]
        assert "component" in report["sources"]["doc_impacted"]
        assert "must-have" in report["sources"]["labeled"]


class TestUnreadableIssues:
    def test_view_failure_falls_back_and_records_a_caveat(self):
        """A missing-fix issue acli cannot read keeps its row (from search)
        and lands in the caveats rather than being silently dropped."""
        fake = fixture()

        def failing_view_many(keys: list[str]) -> dict:
            return {key: (None if key == "RHIDP-103" else fake.by_key.get(key)) for key in keys}

        report = alignment.build_report(
            "2.2", "2.2.0", "rhdh-2.2-candidate", fake.search, failing_view_many
        )
        assert any("RHIDP-103" in c for c in report["caveats"])
        assert [r["key"] for r in report["labeled_missing_fix"]] == ["RHIDP-103"]

    def test_unreadable_candidate_is_not_fabricated_as_stuck(self):
        fake = fixture()

        def failing_view_many(keys: list[str]) -> dict:
            return {key: (None if key == "RHDHPLAN-10" else fake.by_key.get(key)) for key in keys}

        report = alignment.build_report(
            "2.2", "2.2.0", "rhdh-2.2-candidate", fake.search, failing_view_many
        )
        assert [r["key"] for r in report["stuck_candidates"]] == []
        assert any("RHDHPLAN-10" in c for c in report["caveats"])


class TestBootstrap:
    def test_no_docs_team_trace_anywhere_raises_a_clear_error(self):
        fake = fixture()
        for issue_dict in fake.by_key.values():
            issue_dict["fields"]["labels"] = []
            issue_dict["fields"]["customfield_10001"] = None

        try:
            build(fake)
        except RuntimeError as error:
            assert "RHDH Documentation team id" in str(error)
        else:
            raise AssertionError("expected RuntimeError when the team id cannot resolve")

    def test_windowing_finds_the_docs_team_beyond_the_first_results(self):
        """The first labeled matches are not guaranteed to be docs-team work;
        the bootstrap pages through them in windows until one is."""
        fake = fixture()
        # Twenty-five cope-team labeled issues sort ahead of the docs one.
        for n in range(25):
            key = f"RHIDP-7{n:03d}"
            fake.by_key[key] = issue(
                key,
                summary=f"Other team labeled work {n}",
                team=COPE,
                labels=["nice-to-have"],
                fix_versions=["2.2.0"],
            )
        # RHIDP-90 (docs, labeled) still exists; JQL order is insertion order
        # in the fake, so the cope issues are viewed first.
        report = alignment.build_report(
            "2.2", "2.2.0", "rhdh-2.2-candidate", fake.search, fake.view_many
        )
        assert report["docs_team_id"] == DOCS_TEAM_ID

    def test_falls_back_to_team_bearing_children_when_no_labels_exist(self):
        """Early planning: nothing is labeled yet, but doc epics exist, so
        the team id resolves from a child of a doc-impacted Feature."""
        fake = fixture()
        for issue_dict in fake.by_key.values():
            issue_dict["fields"]["labels"] = []

        report = alignment.build_report(
            "2.2", "2.2.0", "rhdh-2.2-candidate", fake.search, fake.view_many
        )
        assert report["docs_team_id"] == DOCS_TEAM_ID
        # With no labels, both docs epics report as engaged-but-unlabeled,
        # priority-sorted: Feature two is the Blocker.
        assert [g["feature"]["key"] for g in report["engaged_unlabeled"]] == [
            "RHDHPLAN-2",
            "RHDHPLAN-1",
        ]
        assert [r["key"] for r in report["must_have"]] == []
