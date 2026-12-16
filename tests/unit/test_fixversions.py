"""Unit tests for rhdh-release-fixversions sync logic."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SKILL_SCRIPTS = (
    Path(__file__).resolve().parents[2]
    / "skills"
    / "release"
    / "rhdh-release-fixversions"
    / "scripts"
)
CORE_PATH = SKILL_SCRIPTS / "_fixversions_core.py"
RELEASE_DATES_PATH = SKILL_SCRIPTS / "_release_dates.py"
STREAM_VERSIONS_PATH = SKILL_SCRIPTS / "_stream_versions.py"


def load_core():
    spec = importlib.util.spec_from_file_location("fixversions_core", CORE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["fixversions_core"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def core():
    return load_core()


def load_release_dates():
    spec = importlib.util.spec_from_file_location("release_dates", RELEASE_DATES_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["release_dates"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def release_dates():
    return load_release_dates()


def load_stream_versions():
    spec = importlib.util.spec_from_file_location("stream_versions", STREAM_VERSIONS_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["stream_versions"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def stream_versions():
    return load_stream_versions()


def _version(name: str, **kwargs):
    base = {
        "id": f"id-{name}",
        "name": name,
        "description": "",
        "startDate": "",
        "releaseDate": "",
        "released": False,
        "archived": False,
    }
    base.update(kwargs)
    return base


def test_compute_plan_creates_missing_projects(core):
    by_project = {
        "RHIDP": {"1.11.0": _version("1.11.0", releaseDate="2026-03-15")},
        "RHDHPLAN": {},
        "RHDHBUGS": {},
    }
    ops = core.compute_plan(by_project)
    creates = [op for op in ops if op["action"] == "create"]
    # 1.11.0 is unreleased with no patch — the stream has not shipped, so
    # no RHDHSUPP mirror operation.
    assert len(creates) == 2
    assert {op["project"] for op in creates} == {"RHDHPLAN", "RHDHBUGS"}


def test_compute_plan_updates_drift(core):
    by_project = {
        "RHIDP": {"1.11.0": _version("1.11.0", released=True)},
        "RHDHPLAN": {"1.11.0": _version("1.11.0", released=False)},
        "RHDHBUGS": {"1.11.0": _version("1.11.0", released=True)},
    }
    ops = core.compute_plan(by_project)
    updates = [op for op in ops if op["action"] == "update"]
    assert len(updates) == 1
    assert updates[0]["project"] == "RHDHPLAN"


def test_compute_plan_defaults_to_unreleased_only(core):
    by_project = {
        "RHIDP": {
            "1.11.0": _version("1.11.0"),
            "1.10.4": _version(
                "1.10.4",
                released=True,
                releaseDate="2026-09-03",
                description="ga",
            ),
        },
        "RHDHPLAN": {
            "1.10.4": _version(
                "1.10.4",
                released=True,
                releaseDate="2026-09-04",
                description="ga-drift",
            ),
        },
        "RHDHBUGS": {
            "1.10.4": _version(
                "1.10.4",
                released=True,
                releaseDate="2026-09-04",
                description="ga-drift",
            ),
        },
    }
    ops = core.compute_plan(by_project)
    assert {op["name"] for op in ops} == {"1.11.0"}
    assert all(op["action"] == "create" for op in ops)

    historical = core.compute_plan(by_project, include_released=True)
    assert any(op["name"] == "1.10.4" for op in historical)


def test_filter_names_unreleased(core):
    by_project = {
        "RHIDP": {
            "1.11.0": _version("1.11.0"),
            "1.10.0": _version("1.10.0", released=True, releaseDate="2026-06-12"),
        },
        "RHDHPLAN": {},
        "RHDHBUGS": {"1.9.10": _version("1.9.10")},
    }
    names = core.filter_names_unreleased(by_project, {"1.11.0", "1.10.0", "1.9.10"})
    assert names == {"1.11.0", "1.9.10"}


def test_orphan_create_peers_is_tagged(core):
    by_project = {
        "RHIDP": {},
        "RHDHPLAN": {},
        "RHDHBUGS": {"1.9.10": _version("1.9.10")},
    }
    ops = core.compute_plan(by_project)
    creates = [op for op in ops if op["action"] == "create"]
    assert len(creates) == 2
    assert all(op.get("orphan") is True for op in creates)
    assert all(op.get("decision") == "create_peers" for op in creates)
    decisions = core.collect_orphan_decisions(ops)
    assert len(decisions) == 1
    assert decisions[0]["decision"] == "create_peers"
    assert decisions[0]["name"] == "1.9.10"


def test_orphan_prune_deletes(core):
    by_project = {
        "RHIDP": {},
        "RHDHPLAN": {},
        "RHDHBUGS": {"1.9.10": _version("1.9.10")},
    }
    ops = core.compute_plan(by_project, prune=True)
    assert len(ops) == 1
    assert ops[0]["action"] == "delete"
    assert ops[0]["decision"] == "delete_orphan"
    assert ops[0]["orphan"] is True


def test_only_names_and_summary(core):
    by_project = {
        "RHIDP": {
            "1.10.6": _version("1.10.6"),
            "2.2.0": _version("2.2.0", releaseDate="2027-02-17"),
            "1.11.0": _version("1.11.0"),
        },
        "RHDHPLAN": {"2.2.0": _version("2.2.0")},
        "RHDHBUGS": {"2.2.0": _version("2.2.0")},
    }
    ops = core.compute_plan(
        by_project,
        only_names={"1.10.6", "2.2.0"},
        override_meta={"releaseDate": "2027-03-10"},
    )
    assert {op["name"] for op in ops} == {"1.10.6", "2.2.0"}
    summary = core.summarize_operations(ops)
    assert summary["create"] == 2  # 1.10.6 on PLAN + BUGS
    assert summary["update"] >= 1
    assert "1.11.0" not in summary["versions"]


def test_versions_needing_release_docs(core):
    by_project = {
        "RHIDP": {
            "1.11.0": _version("1.11.0"),
            "2.2.0": _version(
                "2.2.0",
                startDate="2026-09-22",
                releaseDate="2027-03-10",
            ),
        },
        "RHDHPLAN": {},
        "RHDHBUGS": {},
    }
    needing = core.versions_needing_release_docs(by_project, {"1.11.0", "2.2.0", "9.9.9"})
    assert needing == {"1.11.0", "9.9.9"}


def test_ensure_creates_everywhere_when_absent(core):
    by_project = {"RHIDP": {}, "RHDHPLAN": {}, "RHDHBUGS": {}}
    ops = core.compute_plan(
        by_project,
        only_names={"2.0.0"},
        override_meta={"releaseDate": "2026-06-01"},
    )
    # Nothing exists anywhere, so the stream has not shipped: three managed
    # creates, no RHDHSUPP mirror yet.
    assert len(ops) == 3
    assert all(op["action"] == "create" for op in ops)
    assert ops[0]["fields"]["releaseDate"] == "2026-06-01"


def test_diff_report_flags_missing_and_drift(core):
    by_project = {
        "RHIDP": {"1.10.0": _version("1.10.0")},
        "RHDHPLAN": {"1.10.0": _version("1.10.0", archived=True)},
        "RHDHBUGS": {},
    }
    rows = core.diff_report(by_project)
    row = next(r for r in rows if r["name"] == "1.10.0")
    assert row["canonical_lifecycle"] == "unreleased"
    assert row["projects"]["RHDHBUGS"]["sync"] == "missing"
    assert row["projects"]["RHDHBUGS"]["lifecycle"] is None
    assert row["projects"]["RHDHPLAN"]["lifecycle"] == "archived"
    assert row["projects"]["RHDHPLAN"]["sync"] == "drift"
    assert row["projects"]["RHDHPLAN"]["changed_fields"] == ["archived"]
    assert row["projects"]["RHDHPLAN"]["from"]["archived"] is True
    assert row["projects"]["RHDHPLAN"]["to"]["archived"] is False
    assert row["projects"]["RHDHPLAN"]["startDate"] is None
    assert row["projects"]["RHDHPLAN"]["description"] is None
    assert row["in_sync"] is False
    assert row["lifecycle_aligned"] is False


def test_project_version_view_reports_date_and_description_drift(core):
    target = core.version_meta(
        _version("2.2.0", startDate="2026-09-22", releaseDate="2027-03-10", description="2027Q1")
    )
    current = _version("2.2.0", releaseDate="2027-02-17", description="old")
    view = core.project_version_view(current, target)
    assert view["sync"] == "drift"
    assert view["startDate"] is None
    assert view["releaseDate"] == "2027-02-17"
    assert view["description"] == "old"
    assert view["changed_fields"] == ["description", "startDate", "releaseDate"]
    assert view["from"]["releaseDate"] == "2027-02-17"
    assert view["to"]["releaseDate"] == "2027-03-10"
    assert view["to"]["startDate"] == "2026-09-22"


def test_version_lifecycle_precedence(core):
    assert core.version_lifecycle(_version("1.0", archived=True, released=True)) == "archived"
    assert core.version_lifecycle(_version("1.0", released=True)) == "released"
    assert core.version_lifecycle(_version("1.0")) == "unreleased"


def test_status_report_cross_project(core):
    by_project = {
        "RHIDP": {"1.11.0": _version("1.11.0", released=True, releaseDate="2026-03-01")},
        "RHDHPLAN": {"1.11.0": _version("1.11.0", released=False)},
        "RHDHBUGS": {},
    }
    report = core.status_report(by_project, "1.11.0")
    assert report["found"] is True
    assert report["canonical_lifecycle"] == "released"
    assert report["projects"]["RHIDP"]["lifecycle"] == "released"
    assert report["projects"]["RHDHPLAN"]["lifecycle"] == "unreleased"
    assert report["projects"]["RHDHBUGS"]["present"] is False
    assert report["lifecycle_aligned"] is False


def test_status_report_not_found(core):
    report = core.status_report({"RHIDP": {}, "RHDHPLAN": {}, "RHDHBUGS": {}}, "9.9.9")
    assert report["found"] is False


def test_compute_plan_updates_supp_drift(core):
    by_project = {
        "RHIDP": {
            "2.1.0": _version("2.1.0", releaseDate="2027-03-10"),
            "2.1.1": _version("2.1.1"),  # patch exists — stream has shipped
        },
        "RHDHPLAN": {"2.1.0": _version("2.1.0", releaseDate="2027-03-10")},
        "RHDHBUGS": {"2.1.0": _version("2.1.0", releaseDate="2027-03-10")},
        "RHDHSUPP": {"2.1": _version("2.1")},
    }
    ops = core.compute_plan(by_project)
    supp = [op for op in ops if op["project"] == "RHDHSUPP"]
    assert len(supp) == 1
    assert supp[0]["action"] == "update"
    assert supp[0]["name"] == "2.1"
    assert supp[0]["to"]["releaseDate"] == "2027-03-10"


def test_compute_plan_skips_supp_for_z_streams(core):
    by_project = {
        "RHIDP": {"1.9.7": _version("1.9.7")},
        "RHDHPLAN": {},
        "RHDHBUGS": {},
        "RHDHSUPP": {},
    }
    ops = core.compute_plan(by_project)
    assert all(op["project"] != "RHDHSUPP" for op in ops)


def test_compute_plan_no_supp_op_when_synced(core):
    meta = {"released": True, "releaseDate": "2027-03-10"}
    by_project = {
        "RHIDP": {"2.1.0": _version("2.1.0", **meta)},
        "RHDHPLAN": {"2.1.0": _version("2.1.0", **meta)},
        "RHDHBUGS": {"2.1.0": _version("2.1.0", **meta)},
        "RHDHSUPP": {"2.1": _version("2.1", **meta)},
    }
    ops = core.compute_plan(by_project)
    assert all(op["project"] != "RHDHSUPP" for op in ops)


def test_stream_has_shipped_variants(core):
    unreleased = {
        "RHIDP": {"2.2.0": _version("2.2.0")},
        "RHDHPLAN": {},
        "RHDHBUGS": {},
    }
    assert core.stream_has_shipped(unreleased, "2.2.0") is False

    with_patch = {
        "RHIDP": {"2.2.0": _version("2.2.0"), "2.2.1": _version("2.2.1")},
        "RHDHPLAN": {},
        "RHDHBUGS": {},
    }
    assert core.stream_has_shipped(with_patch, "2.2.0") is True

    released = {
        "RHIDP": {"2.2.0": _version("2.2.0", released=True)},
        "RHDHPLAN": {},
        "RHDHBUGS": {},
    }
    assert core.stream_has_shipped(released, "2.2.0") is True

    # Archived without ever being released is a stream we are not doing.
    abandoned = {
        "RHIDP": {"1.12.0": _version("1.12.0", archived=True)},
        "RHDHPLAN": {},
        "RHDHBUGS": {},
    }
    assert core.stream_has_shipped(abandoned, "1.12.0") is False

    # Released then archived did ship.
    retired = {
        "RHIDP": {"2.0.0": _version("2.0.0", released=True, archived=True)},
        "RHDHPLAN": {},
        "RHDHBUGS": {},
    }
    assert core.stream_has_shipped(retired, "2.0.0") is True

    assert core.stream_has_shipped(unreleased, "not-a-version") is False

    # A patch in any managed project ships the stream — not only RHIDP.
    bugs_only_patch = {
        "RHIDP": {},
        "RHDHPLAN": {},
        "RHDHBUGS": {"2.2.1": _version("2.2.1")},
    }
    assert core.stream_has_shipped(bugs_only_patch, "2.2.0") is True

    # An archived patch still counts — patch existence is the evidence.
    archived_patch = {
        "RHIDP": {"2.2.1": _version("2.2.1", archived=True)},
        "RHDHPLAN": {},
        "RHDHBUGS": {},
    }
    assert core.stream_has_shipped(archived_patch, "2.2.0") is True


def test_views_hide_supp_before_shipping_even_when_present(core):
    by_project = {
        "RHIDP": {"2.2.0": _version("2.2.0", releaseDate="2027-03-10")},
        "RHDHPLAN": {"2.2.0": _version("2.2.0", releaseDate="2027-03-10")},
        "RHDHBUGS": {"2.2.0": _version("2.2.0", releaseDate="2027-03-10")},
        # A stray or hand-created mirror exists, but the stream has not
        # shipped — no view expects it, and its drift cannot mask in_sync.
        "RHDHSUPP": {"2.2": _version("2.2", released=True)},
    }
    report = core.status_report(by_project, "2.2.0")
    assert report["found"] is True
    assert "RHDHSUPP" not in report["projects"]

    row = next(r for r in core.diff_report(by_project) if r["name"] == "2.2.0")
    assert "RHDHSUPP" not in row["projects"]
    assert row["in_sync"] is True

    close = core.close_out_report(
        by_project,
        "2.2.0",
        {"issue_key": "RHDHPLAN-1634", "is_closed": False},
    )
    assert "supp_stream" not in close
    assert not any("RHDHSUPP" in w for w in close["warnings"])


def test_bare_stream_name_unshipped_creates_no_mirror(core):
    by_project = {"RHIDP": {}, "RHDHPLAN": {}, "RHDHBUGS": {}, "RHDHSUPP": {}}
    ops = core.compute_plan(by_project, only_names={"2.2"})
    assert {op["name"] for op in ops} == {"2.2.0"}
    assert len(ops) == 3
    assert all(op["project"] != "RHDHSUPP" for op in ops)


def test_compute_plan_no_supp_op_before_shipping(core):
    by_project = {
        "RHIDP": {"2.2.0": _version("2.2.0", releaseDate="2027-03-10")},
        "RHDHPLAN": {"2.2.0": _version("2.2.0", releaseDate="2027-03-10")},
        "RHDHBUGS": {"2.2.0": _version("2.2.0", releaseDate="2027-03-10")},
        "RHDHSUPP": {},
    }
    ops = core.compute_plan(by_project)
    assert all(op["project"] != "RHDHSUPP" for op in ops)

    # The first patch ships the stream — the mirror appears.
    by_project["RHIDP"]["2.2.1"] = _version("2.2.1")
    ops = core.compute_plan(by_project)
    supp = [op for op in ops if op["project"] == "RHDHSUPP"]
    assert len(supp) == 1
    assert supp[0]["action"] == "create"
    assert supp[0]["name"] == "2.2"
    assert supp[0]["fields"]["releaseDate"] == "2027-03-10"


def test_ensure_released_ships_mirror_in_same_plan(core):
    by_project = {
        "RHIDP": {"2.2.0": _version("2.2.0", releaseDate="2027-03-10")},
        "RHDHPLAN": {"2.2.0": _version("2.2.0", releaseDate="2027-03-10")},
        "RHDHBUGS": {"2.2.0": _version("2.2.0", releaseDate="2027-03-10")},
        "RHDHSUPP": {},
    }
    ops = core.compute_plan(
        by_project,
        only_names={"2.2.0"},
        override_meta={"released": True},
    )
    supp = [op for op in ops if op["project"] == "RHDHSUPP"]
    assert len(supp) == 1
    assert supp[0]["action"] == "create"
    assert supp[0]["name"] == "2.2"
    assert supp[0]["fields"]["released"] is True
    assert supp[0]["fields"]["releaseDate"] == "2027-03-10"


def test_compute_plan_backfills_supp_with_include_released(core):
    from datetime import date

    ga_date = date.today().isoformat()  # always inside the 365-day window
    by_project = {
        "RHIDP": {"1.10.0": _version("1.10.0", released=True, releaseDate=ga_date)},
        "RHDHPLAN": {"1.10.0": _version("1.10.0", released=True, releaseDate=ga_date)},
        "RHDHBUGS": {"1.10.0": _version("1.10.0", released=True, releaseDate=ga_date)},
        "RHDHSUPP": {},
    }
    ops = core.compute_plan(by_project, include_released=True)
    supp = [op for op in ops if op["project"] == "RHDHSUPP"]
    assert len(supp) == 1
    assert supp[0]["action"] == "create"
    assert supp[0]["name"] == "1.10"
    assert supp[0]["fields"]["releaseDate"] == ga_date


def test_status_report_includes_supp_view(core):
    by_project = {
        "RHIDP": {"2.1.0": _version("2.1.0", released=True, releaseDate="2027-03-10")},
        "RHDHPLAN": {"2.1.0": _version("2.1.0", released=True, releaseDate="2027-03-10")},
        "RHDHBUGS": {"2.1.0": _version("2.1.0", released=True, releaseDate="2027-03-10")},
        "RHDHSUPP": {"2.1": _version("2.1", released=False)},
    }
    report = core.status_report(by_project, "2.1.0")
    supp = report["projects"]["RHDHSUPP"]
    assert supp["present"] is True
    assert supp["mapped_from"] == "2.1.0"
    assert supp["lifecycle"] == "unreleased"
    assert supp["sync"] == "drift"


def test_diff_report_includes_supp_view(core):
    by_project = {
        "RHIDP": {"2.1.0": _version("2.1.0", released=True)},
        "RHDHPLAN": {"2.1.0": _version("2.1.0", released=True)},
        "RHDHBUGS": {"2.1.0": _version("2.1.0", released=True)},
        "RHDHSUPP": {},
    }
    rows = core.diff_report(by_project)
    row = next(r for r in rows if r["name"] == "2.1.0")
    assert row["projects"]["RHDHSUPP"]["sync"] == "missing"
    assert row["in_sync"] is False


def test_diff_report_hides_supp_view_before_shipping(core):
    by_project = {
        "RHIDP": {"2.2.0": _version("2.2.0")},
        "RHDHPLAN": {"2.2.0": _version("2.2.0")},
        "RHDHBUGS": {"2.2.0": _version("2.2.0")},
        "RHDHSUPP": {},
    }
    rows = core.diff_report(by_project)
    row = next(r for r in rows if r["name"] == "2.2.0")
    assert "RHDHSUPP" not in row["projects"]
    assert row["in_sync"] is True


def test_orphan_names_from_diff_ignores_supp_presence(core):
    rows = [
        {
            "name": "2.1.0",
            "projects": {
                "RHIDP": {"present": True},
                "RHDHPLAN": {"present": False},
                "RHDHBUGS": {"present": False},
                "RHDHSUPP": {"present": True},
            },
        }
    ]
    assert core.orphan_names_from_diff(rows) == ["2.1.0"]


def test_supp_only_names(core):
    by_project = {
        "RHIDP": {"1.9.7": _version("1.9.7"), "2.1.0": _version("2.1.0")},
        "RHDHPLAN": {},
        "RHDHBUGS": {},
        "RHDHSUPP": {"1.9": _version("1.9"), "2.1": _version("2.1"), "3.0": _version("3.0")},
    }
    assert core.supp_only_names(by_project) == ["3.0"]


def test_close_out_report_supp_missing_is_warning_not_blocker(core):
    released = {"released": True, "releaseDate": "2027-03-10"}
    by_project = {
        "RHIDP": {"2.1.0": _version("2.1.0", **released)},
        "RHDHPLAN": {"2.1.0": _version("2.1.0", **released)},
        "RHDHBUGS": {"2.1.0": _version("2.1.0", **released)},
        "RHDHSUPP": {},
    }
    report = core.close_out_report(
        by_project,
        "2.1.0",
        {"issue_key": "RHDHPLAN-1634", "is_closed": False},
    )
    assert report["ok"] is True
    assert report["supp_stream"]["present"] is False
    assert any("RHDHSUPP" in warning for warning in report["warnings"])


def test_filter_names_unreleased_drops_supp_only_names(core):
    by_project = {
        "RHIDP": {"2.1.0": _version("2.1.0")},
        "RHDHPLAN": {},
        "RHDHBUGS": {},
        "RHDHSUPP": {"2.1": _version("2.1"), "3.0": _version("3.0")},
    }
    names = core.filter_names_unreleased(by_project, core.collect_names(by_project))
    assert names == {"2.1.0"}


def test_compute_plan_expands_bare_stream_names(core):
    by_project = {
        "RHIDP": {"2.1.1": _version("2.1.1")},  # patch exists — stream shipped
        "RHDHPLAN": {},
        "RHDHBUGS": {},
        "RHDHSUPP": {},
    }
    ops = core.compute_plan(by_project, only_names={"2.1"})
    assert {op["name"] for op in ops} == {"2.1.0", "2.1"}
    assert all(op["name"] == "2.1.0" for op in ops if op["project"] != "RHDHSUPP")
    supp = [op for op in ops if op["project"] == "RHDHSUPP"]
    assert len(supp) == 1
    assert supp[0]["name"] == "2.1"
    assert supp[0]["mapped_from"] == "2.1.0"


def test_status_report_expands_bare_stream_name(core):
    by_project = {
        "RHIDP": {"2.1.0": _version("2.1.0", released=True, releaseDate="2027-03-10")},
        "RHDHPLAN": {},
        "RHDHBUGS": {},
        "RHDHSUPP": {},
    }
    report = core.status_report(by_project, "2.1")
    assert report["found"] is True
    assert report["name"] == "2.1.0"
    assert report["projects"]["RHDHSUPP"]["mapped_from"] == "2.1.0"


def test_status_report_not_found_still_reports_supp_stream(core):
    by_project = {
        "RHIDP": {},
        "RHDHPLAN": {},
        "RHDHBUGS": {},
        "RHDHSUPP": {"2.1": _version("2.1", released=True)},
    }
    report = core.status_report(by_project, "2.1.0")
    assert report["found"] is False
    supp = report["projects"]["RHDHSUPP"]
    assert supp["present"] is True
    assert supp["name"] == "2.1"
    assert supp["mapped_from"] == "2.1.0"
    assert supp["lifecycle"] == "released"


def test_close_out_report_warns_on_supp_drift(core):
    released = {"released": True, "releaseDate": "2027-03-10"}
    by_project = {
        "RHIDP": {"2.1.0": _version("2.1.0", **released)},
        "RHDHPLAN": {"2.1.0": _version("2.1.0", **released)},
        "RHDHBUGS": {"2.1.0": _version("2.1.0", **released)},
        "RHDHSUPP": {"2.1": _version("2.1", released=False)},
    }
    report = core.close_out_report(
        by_project,
        "2.1.0",
        {"issue_key": "RHDHPLAN-1634", "is_closed": False},
    )
    assert report["ok"] is True
    assert report["supp_stream"]["sync"] == "drift"
    assert any("drifts from canonical" in warning for warning in report["warnings"])


def test_close_out_report_z_stream_has_no_supp_block(core):
    released = {"released": True, "releaseDate": "2026-08-10"}
    by_project = {
        "RHIDP": {"1.9.8": _version("1.9.8", **released)},
        "RHDHPLAN": {"1.9.8": _version("1.9.8", **released)},
        "RHDHBUGS": {"1.9.8": _version("1.9.8", **released)},
        "RHDHSUPP": {"1.9": _version("1.9", **released)},
    }
    report = core.close_out_report(
        by_project,
        "1.9.8",
        {"issue_key": "RHDHPLAN-1634", "is_closed": False},
    )
    assert "supp_stream" not in report


def test_recency_includes_unreleased_and_drops_old_ga(core):
    from datetime import date

    today = date(2026, 9, 9)
    by_project = {
        "RHIDP": {
            "1.11.0": _version("1.11.0"),
            "1.8.0": _version("1.8.0", released=True, releaseDate="2024-01-15"),
        },
        "RHDHPLAN": {},
        "RHDHBUGS": {},
    }
    names = core.filter_names_by_recency(
        by_project,
        {"1.11.0", "1.8.0"},
        within_days=365,
        today=today,
    )
    assert names == {"1.11.0"}


def test_apply_release_doc_dates_fills_empty_fields(core):
    meta = {
        "name": "2.2.0",
        "description": "",
        "startDate": "",
        "releaseDate": "",
        "released": False,
        "archived": False,
    }
    doc = {
        "issue_key": "RHDHPLAN-9999",
        "milestones": {
            "feature_freeze": "2026-10-01",
            "code_freeze": "2026-11-01",
            "ga_announce": "2026-12-01",
        },
    }
    prior_doc = {
        "issue_key": "RHDHPLAN-8888",
        "milestones": {"code_freeze": "2026-09-15"},
    }
    enriched, sources = core.apply_release_doc_dates(meta, doc, prior_doc)
    assert enriched["releaseDate"] == "2026-12-01"
    # startDate comes from the prior release's code freeze, never from this
    # release's own feature freeze.
    assert enriched["startDate"] == "2026-09-15"
    assert "RHDHPLAN-9999" in sources["releaseDate"]
    assert sources["startDate"] == "RHDHPLAN-8888 (prior code freeze)"


def test_apply_release_doc_dates_without_prior_doc_leaves_start_empty(core):
    meta = {
        "name": "2.2.0",
        "description": "",
        "startDate": "",
        "releaseDate": "",
        "released": False,
        "archived": False,
    }
    doc = {
        "issue_key": "RHDHPLAN-9999",
        "milestones": {"feature_freeze": "2026-10-01", "ga_announce": "2026-12-01"},
    }
    enriched, sources = core.apply_release_doc_dates(meta, doc)
    assert enriched["releaseDate"] == "2026-12-01"
    assert enriched["startDate"] == ""
    assert "startDate" not in sources


def test_apply_release_doc_dates_prior_tbd_leaves_start_empty(core):
    meta = {
        "name": "1.9.7",
        "description": "",
        "startDate": "",
        "releaseDate": "",
        "released": False,
        "archived": False,
    }
    doc = {"issue_key": "RHDHPLAN-1634", "milestones": {"ga_announce": "2026-09-01"}}
    prior_doc = {
        "issue_key": "RHDHPLAN-1600",
        "milestones": {"code_freeze": "TBD", "feature_freeze": "2026-08-01"},
    }
    enriched, sources = core.apply_release_doc_dates(meta, doc, prior_doc)
    assert enriched["releaseDate"] == "2026-09-01"
    assert enriched["startDate"] == ""
    assert "startDate" not in sources


def test_apply_release_doc_dates_existing_start_wins_over_prior(core):
    meta = {
        "name": "2.2.0",
        "description": "",
        "startDate": "2026-09-01",
        "releaseDate": "",
        "released": False,
        "archived": False,
    }
    doc = {"issue_key": "RHDHPLAN-9999", "milestones": {"ga_announce": "2026-12-01"}}
    prior_doc = {
        "issue_key": "RHDHPLAN-8888",
        "milestones": {"code_freeze": "2026-09-15"},
    }
    enriched, sources = core.apply_release_doc_dates(meta, doc, prior_doc)
    assert enriched["startDate"] == "2026-09-01"
    assert "startDate" not in sources


def test_compute_plan_fills_z_stream_start_from_prior_patch(core):
    by_project = {
        "RHIDP": {"1.9.6": _version("1.9.6", released=True, releaseDate="2026-07-01")},
        "RHDHPLAN": {},
        "RHDHBUGS": {},
    }
    release_docs = {
        "1.9.7": {
            "issue_key": "RHDHPLAN-1700",
            "milestones": {"ga_announce": "2026-09-01", "feature_freeze": "2026-08-01"},
        }
    }
    prior_release_docs = {
        "1.9.7": {
            "issue_key": "RHDHPLAN-1699",
            "milestones": {"code_freeze": "2026-07-15"},
        }
    }
    ops = core.compute_plan(
        by_project,
        only_names={"1.9.7"},
        release_docs=release_docs,
        prior_release_docs=prior_release_docs,
    )
    create = next(op for op in ops if op["action"] == "create")
    assert create["fields"]["startDate"] == "2026-07-15"
    assert create["fields"]["releaseDate"] == "2026-09-01"
    assert create["date_sources"]["startDate"] == "RHDHPLAN-1699 (prior code freeze)"


def test_apply_release_doc_respects_existing_dates(core):
    meta = {
        "name": "1.9.8",
        "startDate": "2026-01-01",
        "releaseDate": "2026-02-01",
        "released": False,
        "archived": False,
        "description": "",
    }
    doc = {
        "issue_key": "RHDHPLAN-1634",
        "milestones": {"ga_announce": "2026-08-10"},
    }
    enriched, sources = core.apply_release_doc_dates(meta, doc)
    assert enriched["releaseDate"] == "2026-02-01"
    assert sources == {}


def test_extract_milestone_dates_from_adf_table(release_dates):
    description = {
        "type": "doc",
        "content": [
            {
                "type": "table",
                "content": [
                    {
                        "type": "tableRow",
                        "content": [
                            {
                                "type": "tableCell",
                                "content": [
                                    {
                                        "type": "paragraph",
                                        "content": [{"type": "text", "text": "GA Announce"}],
                                    }
                                ],
                            },
                            {
                                "type": "tableCell",
                                "content": [
                                    {
                                        "type": "paragraph",
                                        "content": [{"type": "text", "text": "2026-08-10"}],
                                    }
                                ],
                            },
                        ],
                    }
                ],
            }
        ],
    }
    dates = release_dates.extract_milestone_dates(description)
    assert dates["ga_announce"] == "2026-08-10"


def _adf_table(*rows):
    return {
        "type": "doc",
        "content": [
            {
                "type": "table",
                "content": [
                    {
                        "type": "tableRow",
                        "content": [
                            {
                                "type": "tableCell",
                                "content": [
                                    {
                                        "type": "paragraph",
                                        "content": [{"type": "text", "text": cell}],
                                    }
                                ],
                            }
                            for cell in row
                        ],
                    }
                    for row in rows
                ],
            }
        ],
    }


def _feature_issue(key, summary, description=None, fix_versions=None):
    return {
        "key": key,
        "fields": {
            "summary": summary,
            "description": description,
            "fixVersions": [{"name": name} for name in (fix_versions or [])],
            "status": {"name": "Release Pending", "statusCategory": {"key": "indeterminate"}},
        },
    }


class _FakeSearchClient:
    def __init__(self, issues):
        self._issues = issues
        self.seen_jql = None
        self.seen_kwargs = None

    def search_issues(self, jql, *, max_results=5, fields=""):
        self.seen_jql = jql
        self.seen_kwargs = {"max_results": max_results, "fields": fields}
        return self._issues

    def get_issue(self, key, *, fields=""):
        return next(issue for issue in self._issues if issue["key"] == key)


def test_release_feature_jql_is_candidate_search(release_dates):
    # JQL has no exact-match operator for summary, so the query stays a
    # tokenized candidate search; exactness is enforced in pick_release_issue.
    jql = release_dates.release_feature_jql("1.0.0")
    assert 'summary ~ "1.0.0"' in jql


def test_pick_release_issue_requires_exact_summary(release_dates):
    decoy = _feature_issue("RHDHPLAN-1322", "RHDH 2.1.0 Release")
    assert release_dates.pick_release_issue([decoy], "1.0.0") is None

    # Substring containment is not enough either: "1.1" is inside "1.10",
    # and "1.0" is inside "1.0.1".
    near_miss = _feature_issue("RHDHPLAN-100", "RHDH 1.10 Release")
    assert release_dates.pick_release_issue([near_miss], "1.1") is None
    patch_trap = _feature_issue("RHDHPLAN-104", "RHDH 1.0.1 Release")
    assert release_dates.pick_release_issue([patch_trap], "1.0") is None

    exact = _feature_issue("RHDHPLAN-101", "RHDH 1.0.0 Release")
    assert release_dates.pick_release_issue([decoy, exact], "1.0.0") is exact

    # Stray surrounding whitespace on an otherwise exact title still matches.
    padded = _feature_issue("RHDHPLAN-102", " RHDH 1.0.0 Release ")
    assert release_dates.pick_release_issue([padded], "1.0.0") is padded


def test_pick_release_issue_accepts_fix_version_with_variant_title(release_dates):
    # Text matching is unreliable for variant titles; the fixVersion field
    # is structured, so a candidate carrying the exact version and naming
    # it in the summary is still the right Feature.
    variant = _feature_issue("RHDHPLAN-105", "RHDH 1.10.0 GA Release", fix_versions=["1.10.0"])
    assert release_dates.pick_release_issue([variant], "1.10.0") is variant


def test_pick_release_issue_rejects_contradicting_fix_versions(release_dates):
    # An exact title with a stale fixVersion (a clone whose summary was
    # corrected but whose fixVersion was not) is a mislabel, not a match.
    clone = _feature_issue("RHDHPLAN-106", "RHDH 1.10.0 Release", fix_versions=["2.2.0"])
    assert release_dates.pick_release_issue([clone], "1.10.0") is None


def test_pick_release_issue_rejects_version_embedded_in_longer_version(release_dates):
    # The tier-2 summary guard must match the version as a whole token:
    # "2.1.0" inside "12.1.0" is a different version, not a name.
    embedded = _feature_issue("RHDHPLAN-108", "RHDH 12.1.0 Release", fix_versions=["2.1.0"])
    assert release_dates.pick_release_issue([embedded], "2.1.0") is None


def test_pick_release_issue_tolerates_null_summary(release_dates):
    null_summary = _feature_issue("RHDHPLAN-109", None, fix_versions=["1.10.0"])
    assert release_dates.pick_release_issue([null_summary], "1.10.0") is None


def test_pick_release_issue_rejects_planning_feature_on_tier_2(release_dates):
    # A planning Feature can carry the fixVersion and name the version;
    # tier 2 additionally demands the word "release" in the summary.
    planning = _feature_issue("RHDHPLAN-110", "RHDH 1.10.0 Planning", fix_versions=["1.10.0"])
    assert release_dates.pick_release_issue([planning], "1.10.0") is None


def test_pick_release_issue_multiple_qualifiers_first_wins(release_dates):
    # Both qualify on tier 2; the first in Jira's created DESC order wins.
    first = _feature_issue("RHDHPLAN-105", "RHDH 1.10.0 GA Release", fix_versions=["1.10.0"])
    second = _feature_issue(
        "RHDHPLAN-107", "RHDH 1.10.0 corrected Release", fix_versions=["1.10.0"]
    )
    assert release_dates.pick_release_issue([first, second], "1.10.0") is first


def test_pick_release_issue_rejects_shared_fix_version_without_summary(release_dates):
    # Planning Features can share the fixVersion and the Release component
    # (RHDHPLAN-1030 "Update support to include OCP 4.21" carries 1.10.0);
    # a summary that never names the version disqualifies them.
    planner = _feature_issue(
        "RHDHPLAN-1030", "Update support to include OCP 4.21", fix_versions=["1.10.0"]
    )
    assert release_dates.pick_release_issue([planner], "1.10.0") is None

    # A fixVersion for a different version proves nothing.
    decoy = _feature_issue("RHDHPLAN-1322", "RHDH 2.1.0 Release text", fix_versions=["2.1.0"])
    assert release_dates.pick_release_issue([decoy], "1.0.0") is None


def test_pick_release_issue_never_falls_back_to_first(release_dates):
    issues = [
        _feature_issue("RHDHPLAN-1322", "RHDH 2.1.0 Release"),
        _feature_issue("RHDHPLAN-983", "RHDH 1.10.0 Release"),
    ]
    # Regression lock: the old behavior returned issues[0] when no summary
    # contained the version, silently attributing the newest release's
    # dates to an unrelated version.
    assert release_dates.pick_release_issue(issues, "1.0.0") is None


def test_lookup_release_doc_expands_bare_stream_name(release_dates):
    issue = _feature_issue(
        "RHDHPLAN-1900",
        "RHDH 2.2.0 Release",
        _adf_table(("GA Announce", "2027-03-10")),
    )
    client = _FakeSearchClient([issue])
    doc = release_dates.lookup_release_doc(client, "2.2")
    assert doc is not None
    assert doc["issue_key"] == "RHDHPLAN-1900"
    # The lookup searched for the expanded release, not the bare stream.
    assert client.seen_jql == release_dates.release_feature_jql("2.2.0")


def test_close_out_report_warns_when_feature_missing(core):
    released = {"released": True, "releaseDate": "2027-03-10"}
    by_project = {
        "RHIDP": {"2.1.0": _version("2.1.0", **released)},
        "RHDHPLAN": {"2.1.0": _version("2.1.0", **released)},
        "RHDHBUGS": {"2.1.0": _version("2.1.0", **released)},
        "RHDHSUPP": {"2.1": _version("2.1", **released)},
    }
    report = core.close_out_report(by_project, "2.1.0", None)
    assert report["ok"] is True
    assert any("No RHDHPLAN release Feature matched" in w for w in report["warnings"])


def test_lookup_release_doc_rejects_decoy_summary(release_dates):
    decoy = _feature_issue(
        "RHDHPLAN-1322",
        "RHDH 2.1.0 Release",
        _adf_table(("GA Announce", "2026-10-28")),
    )
    client = _FakeSearchClient([decoy])
    assert release_dates.lookup_release_doc(client, "1.0.0") is None
    assert release_dates.lookup_release_feature(client, "1.0.0") is None
    # The lookup searched for the version it was given.
    assert client.seen_jql == release_dates.release_feature_jql("1.0.0")


def test_lookup_release_doc_refetches_missing_description(release_dates):
    # Search hits can omit the ADF description; the doc is then re-fetched.
    search_hit = _feature_issue("RHDHPLAN-103", "RHDH 1.0.0 Release", description=None)
    full = _feature_issue(
        "RHDHPLAN-103",
        "RHDH 1.0.0 Release",
        _adf_table(("GA Announce", "2024-06-05")),
    )

    class RefetchClient(_FakeSearchClient):
        def get_issue(self, key, *, fields=""):
            return full

    doc = release_dates.lookup_release_doc(RefetchClient([search_hit]), "1.0.0")
    assert doc is not None
    assert doc["issue_key"] == "RHDHPLAN-103"
    assert doc["milestones"]["ga_announce"] == "2024-06-05"
    assert doc["has_usable_dates"] is True


def test_lookup_release_doc_returns_exact_match(release_dates):
    issue = _feature_issue(
        "RHDHPLAN-101",
        "RHDH 1.0.0 Release",
        _adf_table(
            ("Code Freeze", "2024-05-01"),
            ("GA Announce", "2024-06-05"),
        ),
    )
    client = _FakeSearchClient([issue])
    doc = release_dates.lookup_release_doc(client, "1.0.0")
    assert doc is not None
    assert doc["issue_key"] == "RHDHPLAN-101"
    assert doc["milestones"]["ga_announce"] == "2024-06-05"
    assert doc["milestones"]["code_freeze"] == "2024-05-01"
    assert doc["has_usable_dates"] is True
    # The search carried the fields the pick tiers need.
    assert client.seen_kwargs == {
        "max_results": 20,
        "fields": "summary,description,status,fixVersions",
    }

    feature = release_dates.lookup_release_feature(client, "1.0.0")
    assert feature is not None
    assert feature["issue_key"] == "RHDHPLAN-101"
    assert feature["is_closed"] is False


def test_compute_plan_uses_release_doc_for_new_version(core):
    by_project = {"RHIDP": {}, "RHDHPLAN": {}, "RHDHBUGS": {}}
    release_docs = {
        "2.2.0": {
            "issue_key": "RHDHPLAN-9999",
            "milestones": {"ga_announce": "2026-12-01", "feature_freeze": "2026-10-01"},
        }
    }
    prior_release_docs = {
        "2.2.0": {
            "issue_key": "RHDHPLAN-8888",
            "milestones": {"code_freeze": "2026-09-15"},
        }
    }
    ops = core.compute_plan(
        by_project,
        only_names={"2.2.0"},
        release_docs=release_docs,
        prior_release_docs=prior_release_docs,
    )
    # From scratch the stream has not shipped — three managed creates, no
    # RHDHSUPP mirror yet.
    assert len(ops) == 3
    assert ops[0]["fields"]["releaseDate"] == "2026-12-01"
    assert ops[0]["fields"]["startDate"] == "2026-09-15"
    assert ops[0]["date_sources"]["releaseDate"] == "RHDHPLAN-9999 (ga announce)"
    assert ops[0]["date_sources"]["startDate"] == "RHDHPLAN-8888 (prior code freeze)"


def test_prior_release_name_picks_previous_live_stream(core):
    by_project = {
        "RHIDP": {
            "2.1.0": _version("2.1.0"),  # in flight — still the prior of 2.2.0
            "2.0.0": _version("2.0.0", archived=True),  # never shipped
            "1.12.0": _version("1.12.0", archived=True),  # abandoned stream
            "1.10.0": _version("1.10.0", released=True),
        },
        "RHDHPLAN": {},
        "RHDHBUGS": {},
    }
    assert core.prior_release_name(by_project, "2.2.0") == "2.1.0"
    # 2.0.0 and 1.12.0 are abandoned, so the prior release of 2.1.0 is 1.10.0.
    assert core.prior_release_name(by_project, "2.1.0") == "1.10.0"
    assert core.prior_release_name(by_project, "1.8.0") is None
    assert core.prior_release_name(by_project, "not-a-version") is None


def test_prior_release_name_counts_patch_only_stream(core):
    by_project = {
        "RHIDP": {
            "1.9.1": _version("1.9.1", released=True),
            "1.9.2": _version("1.9.2", released=True),
            "1.8.0": _version("1.8.0", released=True),
        },
        "RHDHPLAN": {},
        "RHDHBUGS": {},
    }
    # No 1.9.0 anywhere, but the stream is alive through its patches.
    assert core.prior_release_name(by_project, "2.0.0") == "1.9.0"


def test_prior_release_name_for_patch_releases(core):
    by_project = {
        "RHIDP": {
            "1.9.0": _version("1.9.0", released=True),
            "1.9.5": _version("1.9.5", released=True),
            "1.9.6": _version("1.9.6", released=True),
        },
        "RHDHPLAN": {},
        "RHDHBUGS": {},
    }
    # A patch starts when the previous patch locks down.
    assert core.prior_release_name(by_project, "1.9.7") == "1.9.6"
    # The first patch follows the stream release.
    assert core.prior_release_name(by_project, "1.9.1") == "1.9.0"
    # A gap falls back to the closest earlier patch.
    assert core.prior_release_name(by_project, "1.9.9") == "1.9.6"


def test_close_out_report_blocks_unreleased(core):
    by_project = {
        "RHIDP": {"1.9.8": _version("1.9.8", released=True, releaseDate="2026-08-10")},
        "RHDHPLAN": {"1.9.8": _version("1.9.8", released=False)},
        "RHDHBUGS": {"1.9.8": _version("1.9.8", released=True, releaseDate="2026-08-10")},
    }
    report = core.close_out_report(
        by_project,
        "1.9.8",
        {
            "found": True,
            "issue_key": "RHDHPLAN-1634",
            "status": "Release Pending",
            "status_category": "indeterminate",
            "is_closed": False,
        },
    )
    assert report["ok"] is False
    assert report["fix_versions_released"] is False
    assert any("RHDHPLAN" in blocker for blocker in report["blockers"])
    assert report["suggested_command"] is not None


def test_close_out_report_ok_when_all_released(core):
    by_project = {
        "RHIDP": {"1.9.8": _version("1.9.8", released=True, releaseDate="2026-08-10")},
        "RHDHPLAN": {"1.9.8": _version("1.9.8", released=True, releaseDate="2026-08-10")},
        "RHDHBUGS": {"1.9.8": _version("1.9.8", released=True, releaseDate="2026-08-10")},
    }
    report = core.close_out_report(
        by_project,
        "1.9.8",
        {
            "found": True,
            "issue_key": "RHDHPLAN-1634",
            "status": "Release Pending",
            "is_closed": False,
        },
    )
    assert report["ok"] is True
    assert report["ready_to_close_release_feature"] is True
    assert report["blockers"] == []


def test_next_z_stream_version(stream_versions):
    assert stream_versions.next_z_stream_version("1.9.8") == "1.9.9"
    assert stream_versions.next_z_stream_version("1.11.0") == "1.11.1"
    assert stream_versions.next_z_stream_version("1.11") is None


def test_next_z_stream_follow_up_prompts_when_supported(core):
    by_project = {"RHIDP": {}, "RHDHPLAN": {}, "RHDHBUGS": {}}
    follow_up = core.next_z_stream_follow_up(
        by_project,
        "1.9.8",
        next_version="1.9.9",
        stream_lifecycle={"stream": "1.9", "supported": True},
        next_release_feature=None,
        release_feature_summary="RHDH 1.9.9 Release",
    )
    assert follow_up is not None
    assert follow_up["prompt_user"] is True
    assert follow_up["needs_fix_version"] is True
    assert follow_up["needs_release_feature"] is True
    assert "1.9.9" in follow_up["prompt_message"]


def test_next_z_stream_follow_up_skips_when_eol(core):
    by_project = {
        "RHIDP": {"1.9.9": _version("1.9.9")},
        "RHDHPLAN": {"1.9.9": _version("1.9.9")},
        "RHDHBUGS": {"1.9.9": _version("1.9.9")},
    }
    follow_up = core.next_z_stream_follow_up(
        by_project,
        "1.9.8",
        next_version="1.9.9",
        stream_lifecycle={"stream": "1.9", "supported": False, "type": "End of life"},
        next_release_feature={"found": True, "issue_key": "RHDHPLAN-9999"},
        release_feature_summary="RHDH 1.9.9 Release",
    )
    assert follow_up["prompt_user"] is False
    assert follow_up["needs_fix_version"] is False


def test_close_out_report_includes_next_z_stream(core):
    by_project = {"RHIDP": {}, "RHDHPLAN": {}, "RHDHBUGS": {}}
    next_z = {
        "next_version": "1.9.9",
        "prompt_user": True,
        "prompt_message": "Create fix version 1.9.9?",
    }
    report = core.close_out_report(
        by_project,
        "1.9.8",
        {"issue_key": "RHDHPLAN-1634", "is_closed": False},
        next_z_stream=next_z,
    )
    assert report["prompt_user"] is True
    assert report["next_z_stream"]["next_version"] == "1.9.9"


def test_release_feature_is_closed(release_dates):
    assert release_dates.release_feature_is_closed({"status_category": "done"}) is True
    assert release_dates.release_feature_is_closed({"status": "Closed"}) is True
    assert release_dates.release_feature_is_closed({"status": "Release Pending"}) is False


def test_recency_includes_recently_released(core):
    from datetime import date

    today = date(2026, 9, 9)
    by_project = {
        "RHIDP": {
            "1.10.3": _version("1.10.3", released=True, releaseDate="2026-03-01"),
        },
        "RHDHPLAN": {},
        "RHDHBUGS": {},
    }
    names = core.filter_names_by_recency(
        by_project,
        {"1.10.3"},
        within_days=365,
        today=today,
    )
    assert names == {"1.10.3"}


CLI_PATH = SKILL_SCRIPTS / "fixversions.py"


def load_cli():
    scripts = str(SKILL_SCRIPTS)
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    spec = importlib.util.spec_from_file_location("fixversions_cli", CLI_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["fixversions_cli"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def cli():
    return load_cli()


def test_check_project_row_read_only_vs_pass(cli):
    read_only = cli._build_check_project_row(
        "RHIDP",
        version_count=10,
        lifecycle_counts={"archived": 0, "released": 5, "unreleased": 5},
        browse_projects=True,
        administer_projects=False,
    )
    assert read_only["status"] == "read_only"
    assert "warning" in read_only
    assert read_only["administer_projects"] is False

    write_ok = cli._build_check_project_row(
        "RHIDP",
        version_count=10,
        lifecycle_counts={"archived": 0, "released": 5, "unreleased": 5},
        browse_projects=True,
        administer_projects=True,
    )
    assert write_ok["status"] == "pass"
    assert "warning" not in write_ok


def test_refuse_apply_outcomes_skips_all(cli):
    ops = [
        {"action": "create", "project": "RHIDP", "name": "1.10.6"},
        {"action": "update", "project": "RHDHPLAN", "name": "2.2.0"},
    ]
    outcomes = cli._refuse_apply_outcomes(ops)
    assert len(outcomes) == 2
    assert all(o["status"] == "skipped" for o in outcomes)
    assert "Administer Projects" in outcomes[0]["reason"]


def test_is_permission_error_detects_admin_messages(cli):
    assert cli._is_permission_error(
        "You must have global or project administrator rights in order to modify versions."
    )
    assert cli._is_permission_error(
        "Project with key 'RHIDP' either does not exist or you do not have permission to create versions in it."
    )
    assert not cli._is_permission_error("Jira HTTP 500 internal error")


def test_build_check_supp_row_read_only_and_pass(cli):
    read_only = cli._build_check_supp_row(
        {
            "status": "read_only",
            "browse_projects": True,
            "administer_projects": False,
        }
    )
    assert read_only["status"] == "read_only"
    assert read_only["derived"] is True
    assert "skipped" in read_only["warning"]

    passed = cli._build_check_supp_row(
        {
            "status": "pass",
            "browse_projects": True,
            "administer_projects": True,
        }
    )
    assert passed["status"] == "pass"
    assert "warning" not in passed


def test_expand_stream_name(cli):
    assert cli.expand_stream_name("2.1") == "2.1.0"
    assert cli.expand_stream_name("1.10") == "1.10.0"
    assert cli.expand_stream_name("2.1.0") == "2.1.0"
    assert cli.expand_stream_name("1.9.7") == "1.9.7"
    assert cli.expand_stream_name("next") == "next"


def test_parse_named_versions_expands_stream_names(cli):
    from types import SimpleNamespace

    args = SimpleNamespace(name=None, names="2.1, 1.10.0")
    assert cli._parse_named_versions(args) == {"2.1.0", "1.10.0"}

    args = SimpleNamespace(name="2.1", names=None)
    assert cli._parse_named_versions(args) == {"2.1.0"}


def test_preflight_skip_reason_supp_variants(cli):
    supp_op = {"action": "create", "project": "RHDHSUPP", "name": "2.1"}
    managed_op = {"action": "create", "project": "RHIDP", "name": "2.1.0"}

    # Missing RHDHSUPP admin skips only supp operations.
    assert (
        cli._preflight_skip_reason(supp_op, supp_admin=False, skip_supp=None, skip_remaining=None)
        is not None
    )
    assert (
        cli._preflight_skip_reason(
            managed_op, supp_admin=False, skip_supp=None, skip_remaining=None
        )
        is None
    )

    # A managed permission failure still blocks everything.
    assert (
        cli._preflight_skip_reason(
            managed_op, supp_admin=True, skip_supp=None, skip_remaining="blocked"
        )
        == "blocked"
    )

    # A supp permission failure blocks only supp operations.
    assert (
        cli._preflight_skip_reason(
            supp_op, supp_admin=True, skip_supp="supp blocked", skip_remaining=None
        )
        == "supp blocked"
    )


def test_permission_skip_scope(cli):
    assert cli._permission_skip_scope({"project": "RHDHSUPP"}) == "supp"
    assert cli._permission_skip_scope({"project": "RHIDP"}) == "all"


def test_load_by_project_degrades_on_supp_failure(cli):
    class FakeClient:
        def list_versions(self, project):
            if project == "RHDHSUPP":
                raise RuntimeError("Jira HTTP 403 GET /project/RHDHSUPP/versions")
            return [{"name": "2.1.0", "id": "id-1"}]

    by_project, supp_error = cli.load_by_project(FakeClient())
    assert by_project["RHIDP"]["2.1.0"]["id"] == "id-1"
    assert by_project["RHDHSUPP"] == {}
    assert supp_error is not None
    assert "403" in supp_error


def test_load_by_project_raises_on_managed_failure(cli):
    class FakeClient:
        def list_versions(self, project):
            if project == "RHIDP":
                raise RuntimeError("Jira HTTP 500 GET /project/RHIDP/versions")
            return []

    with pytest.raises(RuntimeError):
        cli.load_by_project(FakeClient())


def test_recency_names_all_versions_excludes_supp_only_names(cli):
    from types import SimpleNamespace

    by_project = {
        "RHIDP": {"2.1.0": _version("2.1.0")},
        "RHDHPLAN": {},
        "RHDHBUGS": {},
        "RHDHSUPP": {"2.1": _version("2.1"), "3.0": _version("3.0")},
    }
    args = SimpleNamespace(all_versions=True)
    names, meta = cli._recency_names(args, by_project)
    assert names == {"2.1.0"}
    assert meta["scope"] == "all"


def test_close_out_report_expands_bare_stream_name(core):
    released = {"released": True, "releaseDate": "2027-03-10"}
    by_project = {
        "RHIDP": {"2.1.0": _version("2.1.0", **released)},
        "RHDHPLAN": {"2.1.0": _version("2.1.0", **released)},
        "RHDHBUGS": {"2.1.0": _version("2.1.0", **released)},
        "RHDHSUPP": {"2.1": _version("2.1", **released)},
    }
    report = core.close_out_report(
        by_project,
        "2.1",
        {"issue_key": "RHDHPLAN-1634", "is_closed": False},
    )
    assert report["version"] == "2.1.0"
    assert report["supp_stream"]["present"] is True


def test_prune_never_touches_supp_versions(core):
    by_project = {
        "RHIDP": {},
        "RHDHPLAN": {},
        "RHDHBUGS": {"2.1.0": _version("2.1.0")},
        "RHDHSUPP": {"2.1": _version("2.1"), "9.9": _version("9.9")},
    }
    ops = core.compute_plan(by_project, prune=True)
    assert all(op["project"] != "RHDHSUPP" for op in ops)
    assert [op["action"] for op in ops] == ["delete"]
    assert ops[0]["project"] == "RHDHBUGS"


class _FakeAuth:
    server = "https://jira.example"
    deployment = "production"
    auth_source = "test"


def _install_fake_client(cli, monkeypatch, client_cls):
    monkeypatch.setattr(cli, "resolve_jira_auth", lambda staging=False: _FakeAuth())
    monkeypatch.setattr(cli, "JiraVersionClient", client_cls)


def test_cmd_apply_skips_supp_ops_without_supp_admin(cli, monkeypatch, tmp_path, capsys):
    import json
    from types import SimpleNamespace

    created: list[tuple[str, str]] = []

    class FakeClient:
        def __init__(self, auth):
            pass

        def my_permissions(self, project, *, permissions=""):
            return {
                "BROWSE_PROJECTS": True,
                "ADMINISTER_PROJECTS": project != "RHDHSUPP",
            }

        def list_versions(self, project):
            return []

        def create_version(self, project, fields):
            created.append((project, fields["name"]))
            return {"id": f"new-{len(created)}"}

    _install_fake_client(cli, monkeypatch, FakeClient)
    plan = {
        "operations": [
            {"action": "create", "project": "RHIDP", "name": "2.1.0", "fields": {"name": "2.1.0"}},
            {"action": "create", "project": "RHDHSUPP", "name": "2.1", "fields": {"name": "2.1"}},
        ]
    }
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    args = SimpleNamespace(plan=str(plan_path), staging=False, move_issues_to=None)
    rc = cli.cmd_apply(args)
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert created == [("RHIDP", "2.1.0")]
    statuses = {o["name"]: o["status"] for o in out["outcomes"]}
    assert statuses["2.1.0"] == "ok"
    assert statuses["2.1"] == "skipped"


def test_cmd_diff_reports_supp_only_and_orphans_exclude_supp(cli, monkeypatch, capsys):
    import json
    from types import SimpleNamespace

    def _v(name):
        return {
            "id": f"id-{name}",
            "name": name,
            "description": "",
            "startDate": "",
            "releaseDate": "",
            "released": False,
            "archived": False,
        }

    class FakeClient:
        def __init__(self, auth):
            pass

        def list_versions(self, project):
            data = {
                "RHIDP": [_v("2.1.0")],
                "RHDHPLAN": [],
                "RHDHBUGS": [],
                "RHDHSUPP": [_v("2.1"), _v("3.0")],
            }
            return data.get(project, [])

    _install_fake_client(cli, monkeypatch, FakeClient)
    args = SimpleNamespace(staging=False, prune=True)
    rc = cli.cmd_diff(args)
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["supp_only_versions"] == ["3.0"]
    # 2.1.0 lives only in RHIDP among managed projects — still an orphan even
    # though RHDHSUPP holds the 2.1 mirror.
    assert out["orphans"] == ["2.1.0"]
