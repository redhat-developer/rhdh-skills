"""Offline behavior tests for the RC plan, the trigger guard, and the smoke inputs.

The fixtures mirror a real 2.1.1 RC1 announcement and the registry state that
followed it: the catalog index tag was re-pushed hours after the announcement
while the announced digest stayed pullable, and old CI tags are garbage-collected
with their history. Nothing here reaches the network.
"""

from __future__ import annotations

import importlib.util
import io
import json
import shlex
import sys
import tarfile
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = PROJECT_ROOT / "skills" / "release" / "rhdh-rc-verify" / "scripts" / "rc_verify.py"
SPEC = importlib.util.spec_from_file_location("rc_verify_plan", SCRIPT)
assert SPEC and SPEC.loader
RC = importlib.util.module_from_spec(SPEC)
sys.modules["rc_verify_plan"] = RC
SPEC.loader.exec_module(RC)

HUB_DIGEST = "sha256:65985a0773ecfeb4d93aeb854278ce8198e0da15ad5c5f8a74629907b82dacbf"
HUB_CHILD = "sha256:aa4bb928a4f0a66afd472ea27e2b3a520f59f22340abb4d35831ad3a91a57309"
HUB_MOVED = "sha256:" + "b" * 64
INDEX_ANNOUNCED = "sha256:b343353bda82e7cb8e523e1b1e82711f7c7608866f96a62a1640f370af44f36a"
INDEX_CHILD = "sha256:68a14386ea81d7a89b31c4575915f8c0b9655bb986004f28dc36b0d8017169dd"
INDEX_REPUSHED = "sha256:7c35abc89d3c8681bed5bce5ea08729ec6eeaa352f015b2774153a72551b5cd4"
CHART_ANNOUNCED = "sha256:56938625b1be2ddc266876cdcd27b8d8c2302144a3a3d05d66b7144abbdfd2f7"
CHART_TAG = "sha256:7bf466471839a93b3e0fabed77e48fdd8943c202835e20dbbf784d65f683b6b6"
MUST_GATHER_DIGEST = "sha256:88acc7278f4c5c3bbafab25b5f4190ed56335c6c4cdd2c6fac2dadc554820e6c"
BUILD_IMAGE = "sha256:" + "c" * 64
LAYER = "sha256:" + "a" * 64
HELM_MEDIA_TYPE = "application/vnd.cncf.helm.chart.content.v1.tar+gzip"

ANNOUNCEMENT_211 = f"""\
*:announcement: 2.1.1 RC1 is available + ready for testing :announcement:*
quay.io/rhdh/rhdh-hub-rhel10@{HUB_DIGEST} (2.1-169)
quay.io/rhdh/chart@{CHART_ANNOUNCED} (2.1-258)
quay.io/rhdh/plugin-catalog-index@{INDEX_ANNOUNCED} (2.1-134)
./install.sh 2.1-258-CI --namespace rhdh-2-1-1-rc1
"""
ANNOUNCEMENT_210 = ANNOUNCEMENT_211.replace("2.1.1 RC1", "2.1.0 RC1").replace(
    "rhdh-2-1-1-rc1", "rhdh-2-1-0-rc1"
)
# A digest-only image line: the announcement names no tag for it.
ANNOUNCEMENT_TAGLESS_MUST_GATHER = ANNOUNCEMENT_211.replace(
    "./install.sh 2.1-258-CI",
    f"quay.io/rhdh/rhdh-must-gather-rhel10@{MUST_GATHER_DIGEST}\n./install.sh 2.1-258-CI",
)
# Neither the hub nor the index carries a tag, so the announcement is incomplete.
ANNOUNCEMENT_TAGLESS_CORE = ANNOUNCEMENT_211.replace(
    f"@{HUB_DIGEST} (2.1-169)", f"@{HUB_DIGEST}"
).replace(f"@{INDEX_ANNOUNCED} (2.1-134)", f"@{INDEX_ANNOUNCED}")

# The z-stream core plus every kind of job that is listed but does not count.
Z_RHDH = [
    "e2e-ocp-helm-nightly",
    "e2e-ocp-operator-nightly",
    "e2e-ocp-helm-upgrade-nightly",
    "e2e-aks-helm-nightly",
    "e2e-eks-helm-nightly",
    "e2e-aks-operator-nightly",
    "e2e-eks-operator-nightly",
    "e2e-gke-helm-nightly",
    "e2e-osd-gcp-helm-nightly",
    "e2e-ocp-v4-18-helm-nightly",
    "e2e-ocp-v5-0-helm-nightly",
    "e2e-ocp-helm-fips-nightly",
]
Z_OVERLAYS = ["e2e-ocp-helm-nightly", "e2e-ocp-operator-nightly"]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """No test may reach the network or run a native CLI."""

    def unexpected_io(*_args, **_kwargs):
        pytest.fail("Unexpected network or subprocess access")

    monkeypatch.setattr(RC.OPENER, "open", unexpected_io)
    monkeypatch.setattr(RC.subprocess, "run", unexpected_io)


def chart_layer(values: str) -> bytes:
    """Build the gzipped chart layer a Helm OCI manifest points at."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        data = values.encode()
        info = tarfile.TarInfo("chart/values.yaml")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


VALUES_PINNING_RC = f"""\
catalogIndex:
  image:
    registry: quay.io
    repository: rhdh/plugin-catalog-index
    tag: ''
    digest: {INDEX_ANNOUNCED}
"""


def helm_manifest(digest: str, version: str = "2.1-258-CI") -> dict:
    return {
        "status": 200,
        "digest": digest,
        "media_type": "application/vnd.oci.image.manifest.v1+json",
        "body": {
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {"mediaType": "application/vnd.cncf.helm.config.v1+json"},
            "annotations": {"org.opencontainers.image.version": version},
            "layers": [{"mediaType": HELM_MEDIA_TYPE, "digest": LAYER, "size": 1}],
        },
    }


def build_manifest(digest: str) -> dict:
    """The pipeline's build image: an OCI image, not a Helm chart."""
    return {
        "status": 200,
        "digest": digest,
        "media_type": "application/vnd.oci.image.manifest.v1+json",
        "body": {
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {"mediaType": "application/vnd.oci.image.config.v1+json"},
            "annotations": {"org.opencontainers.image.version": "2.1-258"},
            "layers": [
                {"mediaType": "application/vnd.oci.image.layer.v1.tar+gzip", "digest": LAYER}
            ],
        },
    }


def index_manifest(digest: str, children=()) -> dict:
    return {
        "status": 200,
        "digest": digest,
        "media_type": "application/vnd.oci.image.index.v1+json",
        "body": {
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [
                {
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "digest": child,
                    "platform": {"architecture": "amd64", "os": "linux"},
                }
                for child in children
            ],
        },
    }


class FakeQuay:
    """A registry stand-in keyed by (repository, reference), blob, and tag history."""

    def __init__(self, manifests=None, blobs=None, history=None, unreadable_history=()):
        self.manifests = manifests or {}
        self.blobs = blobs or {}
        self.history = history or {}
        self.unreadable_history = set(unreadable_history)

    def manifest(self, repository, reference):
        return self.manifests.get(
            (repository, reference),
            {"status": 404, "digest": None, "media_type": None, "body": None},
        )

    def children(self, manifest):
        return [
            {"digest": child.get("digest"), "platform": child.get("platform") or {}}
            for child in (manifest.get("body") or {}).get("manifests") or []
        ]

    def blob(self, repository, digest):  # noqa: ARG002 - signature is the contract
        return self.blobs[digest]

    def tags(self, repository, like):  # noqa: ARG002 - signature is the contract
        return []

    def tag_history(self, repository, tag):
        if (repository, tag) in self.unreadable_history:
            raise RC.RcVerifyError(f"Quay tag history for {repository}:{tag} returned HTTP 500")
        return self.history.get((repository, tag), [])


CHART_HISTORY = {
    ("rhdh/chart", "2.1-258-CI"): [
        {"name": "2.1-258-CI", "digest": CHART_ANNOUNCED, "start_ts": 1797481670, "end_ts": None},
    ]
}


def registry(manifests=None, *, remove=(), history=None, unreadable_history=()) -> FakeQuay:
    """A registry that agrees with the announcement, with named exceptions."""
    base = {
        ("rhdh/rhdh-hub-rhel10", "2.1-169"): index_manifest(HUB_DIGEST, [HUB_CHILD]),
        ("rhdh/rhdh-hub-rhel10", HUB_DIGEST): index_manifest(HUB_DIGEST, [HUB_CHILD]),
        ("rhdh/plugin-catalog-index", "2.1-134"): index_manifest(INDEX_ANNOUNCED, [INDEX_CHILD]),
        ("rhdh/plugin-catalog-index", INDEX_ANNOUNCED): index_manifest(
            INDEX_ANNOUNCED, [INDEX_CHILD]
        ),
        ("rhdh/chart", "2.1-258-CI"): helm_manifest(CHART_ANNOUNCED),
    }
    base.update(manifests or {})
    for key in remove:
        del base[key]
    chart_history = dict(CHART_HISTORY)
    chart_history.update(history or {})
    return FakeQuay(
        manifests=base,
        blobs={LAYER: chart_layer(VALUES_PINNING_RC)},
        history=chart_history,
        unreadable_history=unreadable_history,
    )


def repushed_index(**kwargs) -> FakeQuay:
    """The 2.1.1 RC1 shape: the tag moved, the announced digest is still there."""
    return registry(
        manifests={
            ("rhdh/plugin-catalog-index", "2.1-134"): index_manifest(INDEX_REPUSHED, [INDEX_CHILD]),
            ("rhdh/plugin-catalog-index", INDEX_REPUSHED): index_manifest(
                INDEX_REPUSHED, [INDEX_CHILD]
            ),
        },
        **kwargs,
    )


def preflight_for(quay: FakeQuay, text: str = ANNOUNCEMENT_211) -> dict:
    return RC.preflight(RC.parse_announcement(text), quay)


def job_entry(repo_key: str, name: str, verdict: str, result: str) -> dict:
    best = None
    runs = []
    if verdict != "not-run":
        best = {
            "id": "1",
            "started": "2026-12-17T02:30:41Z",
            "result": result,
            "url": f"https://prow.example/{repo_key}/{name}",
            "short": name,
            "verdict": verdict,
            "components": {},
            "overrides": {},
        }
        runs = [best]
    return {
        "repo": RC.REPOS[repo_key],
        "repo_key": repo_key,
        "name": name,
        "runs": runs,
        "best_run": best,
        "verdict": verdict,
        "running": None,
    }


def scan_fixture(rhdh, overlays, runs=None) -> dict:
    """A scan with one entry per configured job; `runs` overrides the verdict."""
    runs = runs or {}
    jobs = []
    for repo_key, names in (("rhdh", rhdh), ("overlays", overlays)):
        for name in names:
            verdict, result = runs.get((repo_key, name), ("rc", "SUCCESS"))
            jobs.append(job_entry(repo_key, name, verdict, result))
    return {
        "version": "2.1.1",
        "branch": "release-2.1",
        "since": "2026-12-16T00:00:00Z",
        "configured": {"rhdh": list(rhdh), "overlays": list(overlays)},
        "jobs": jobs,
        "problems": [],
    }


def gap_scan(runs=None) -> dict:
    runs = runs or {("rhdh", "e2e-ocp-helm-nightly"): ("older", "SUCCESS")}
    return scan_fixture(["e2e-ocp-helm-nightly"], ["e2e-ocp-helm-nightly"], runs)


# --- Preflight: pruned builds ---


def test_preflight_marks_a_tag_and_digest_that_are_both_gone_as_pruned():
    quay = registry(
        remove=[
            ("rhdh/plugin-catalog-index", "2.1-134"),
            ("rhdh/plugin-catalog-index", INDEX_ANNOUNCED),
        ]
    )
    report = preflight_for(quay)

    assert report["components"]["catalog-index"]["state"] == "pruned"
    assert report["ok"] is False
    assert any("garbage-collected" in problem for problem in report["problems"])


def test_preflight_keeps_a_wrong_tag_missing_when_the_announced_digest_exists():
    report = preflight_for(registry(remove=[("rhdh/plugin-catalog-index", "2.1-134")]))

    assert report["components"]["catalog-index"]["state"] == "missing"


def test_preflight_marks_a_tag_whose_history_carries_the_announced_digest_as_pruned():
    history = {
        ("rhdh/plugin-catalog-index", "2.1-134"): [
            {"name": "2.1-134", "digest": INDEX_ANNOUNCED, "start_ts": 1, "end_ts": 2},
        ]
    }
    report = preflight_for(
        registry(
            remove=[
                ("rhdh/plugin-catalog-index", "2.1-134"),
                ("rhdh/plugin-catalog-index", INDEX_ANNOUNCED),
            ],
            history=history,
        )
    )

    assert report["components"]["catalog-index"]["state"] == "pruned"


def test_preflight_marks_a_tag_whose_history_carries_another_build_as_missing():
    history = {
        ("rhdh/plugin-catalog-index", "2.1-134"): [
            {"name": "2.1-134", "digest": INDEX_REPUSHED, "start_ts": 1, "end_ts": 2},
        ]
    }
    report = preflight_for(
        registry(
            remove=[
                ("rhdh/plugin-catalog-index", "2.1-134"),
                ("rhdh/plugin-catalog-index", INDEX_ANNOUNCED),
            ],
            history=history,
        )
    )

    assert report["components"]["catalog-index"]["state"] == "missing"


def test_preflight_resolves_a_digest_only_image_by_digest_not_by_an_empty_tag():
    announcement = RC.parse_announcement(ANNOUNCEMENT_TAGLESS_MUST_GATHER)
    must_gather = announcement["components"]["must-gather"]
    assert must_gather["tag"] == ""
    assert must_gather["digest"] == MUST_GATHER_DIGEST

    report = RC.preflight(
        announcement,
        registry(
            manifests={
                ("rhdh/rhdh-must-gather-rhel10", MUST_GATHER_DIGEST): index_manifest(
                    MUST_GATHER_DIGEST, []
                ),
            }
        ),
    )

    entry = report["components"]["must-gather"]
    assert entry["state"] == "match"
    assert entry["resolved_digest"] == MUST_GATHER_DIGEST
    assert report["ok"] is True


def test_a_digest_only_image_whose_digest_is_gone_is_pruned_not_missing():
    report = RC.preflight(RC.parse_announcement(ANNOUNCEMENT_TAGLESS_MUST_GATHER), registry())

    entry = report["components"]["must-gather"]
    assert entry["state"] == "pruned"
    assert report["ok"] is False


def test_a_gone_tag_with_an_unreadable_history_is_unknown_not_pruned():
    report = preflight_for(
        registry(
            remove=[
                ("rhdh/plugin-catalog-index", "2.1-134"),
                ("rhdh/plugin-catalog-index", INDEX_ANNOUNCED),
            ],
            unreadable_history=[("rhdh/plugin-catalog-index", "2.1-134")],
        )
    )

    assert report["components"]["catalog-index"]["state"] == "unknown"
    assert any("tag history" in problem for problem in report["problems"])


# --- Plan: the trigger guard ---


def test_plan_pins_a_repushed_catalog_index_by_its_announced_digest():
    preflight = preflight_for(repushed_index())
    assert preflight["components"]["catalog-index"]["state"] == "tag-moved"

    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), gap_scan(), preflight)

    assert report["required"]
    for row in report["required"]:
        trigger = row["trigger"]
        assert trigger["blocked"] is False
        assert f"quay.io/rhdh/plugin-catalog-index@{INDEX_ANNOUNCED}" in trigger["args"]
        assert not any("2.1-134" in arg for arg in trigger["args"])


def test_plan_allows_a_digest_pin_when_only_the_index_tag_is_gone():
    preflight = preflight_for(registry(remove=[("rhdh/plugin-catalog-index", "2.1-134")]))
    assert preflight["components"]["catalog-index"]["state"] == "missing"

    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), gap_scan(), preflight)

    assert report["required"]
    for row in report["required"]:
        assert row["trigger"]["blocked"] is False
        assert f"quay.io/rhdh/plugin-catalog-index@{INDEX_ANNOUNCED}" in row["trigger"]["args"]


def test_plan_blocks_a_digest_pin_when_the_index_tag_and_digest_are_gone():
    history = {
        ("rhdh/plugin-catalog-index", "2.1-134"): [
            {"name": "2.1-134", "digest": INDEX_REPUSHED, "start_ts": 1, "end_ts": 2},
        ]
    }
    preflight = preflight_for(
        registry(
            remove=[
                ("rhdh/plugin-catalog-index", "2.1-134"),
                ("rhdh/plugin-catalog-index", INDEX_ANNOUNCED),
            ],
            history=history,
        )
    )
    assert preflight["components"]["catalog-index"]["state"] == "missing"

    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), gap_scan(), preflight)

    for row in report["required"]:
        assert row["trigger"]["blocked"] is True
        assert INDEX_ANNOUNCED in row["trigger"]["blocked_reason"]


def test_plan_blocks_a_digest_pin_whose_digest_is_gone():
    preflight = preflight_for(repushed_index())
    preflight["components"]["catalog-index"]["state"] = "mismatch"

    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), gap_scan(), preflight)

    for row in report["required"]:
        assert row["trigger"]["blocked"] is True
        assert INDEX_ANNOUNCED in row["trigger"]["blocked_reason"]
        assert "mismatch" in row["trigger"]["blocked_reason"]


def test_plan_allows_a_never_repointed_build_tag_with_the_announced_version():
    preflight = preflight_for(
        registry(
            manifests={
                ("rhdh/chart", "2.1-258-CI"): helm_manifest(CHART_TAG),
                ("rhdh/chart", CHART_ANNOUNCED): index_manifest(CHART_ANNOUNCED, [BUILD_IMAGE]),
                ("rhdh/chart", BUILD_IMAGE): build_manifest(BUILD_IMAGE),
            }
        )
    )

    assert preflight["chart"]["state"] == "tag-moved"
    assert preflight["chart"]["same_build"] == "unmoved-build-tag"
    assert preflight["chart"]["same_build_note"] is None
    # A proven build is the usual shape: a note, not a problem.
    assert not any(CHART_TAG in problem for problem in preflight["problems"])
    assert any(CHART_TAG in note and "same build" in note for note in preflight["notes"])

    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), gap_scan(), preflight)

    assert report["required"][0]["trigger"]["blocked"] is False


def test_plan_allows_the_announced_oci_index_and_the_helm_manifest_under_it():
    preflight = preflight_for(
        registry(
            manifests={
                ("rhdh/chart", "2.1-258-CI"): helm_manifest(CHART_TAG),
                ("rhdh/chart", CHART_ANNOUNCED): index_manifest(CHART_ANNOUNCED, [CHART_TAG]),
                ("rhdh/chart", CHART_TAG): helm_manifest(CHART_TAG),
            }
        )
    )

    assert preflight["chart"]["state"] == "tag-moved"
    assert preflight["chart"]["resolved_digest"] == CHART_TAG
    assert CHART_TAG in preflight["chart"]["announced_children"]
    assert preflight["chart"]["same_build"] == "child"

    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), gap_scan(), preflight)

    assert report["required"][0]["trigger"]["blocked"] is False


def test_plan_blocks_a_chart_tag_that_was_repointed():
    history = {
        ("rhdh/chart", "2.1-258-CI"): [
            {"name": "2.1-258-CI", "digest": CHART_ANNOUNCED, "start_ts": 1, "end_ts": 2},
            {"name": "2.1-258-CI", "digest": CHART_TAG, "start_ts": 2, "end_ts": None},
        ]
    }
    preflight = preflight_for(
        registry(
            manifests={
                ("rhdh/chart", "2.1-258-CI"): helm_manifest(CHART_TAG),
                ("rhdh/chart", CHART_ANNOUNCED): helm_manifest(CHART_ANNOUNCED),
            },
            history=history,
        )
    )
    assert preflight["chart"]["state"] == "tag-moved"
    assert preflight["chart"]["same_build"] is None
    assert "re-pointed" in preflight["chart"]["same_build_note"]

    helm = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), gap_scan(), preflight)
    reason = helm["required"][0]["trigger"]["blocked_reason"]
    assert helm["required"][0]["trigger"]["blocked"] is True
    assert "2.1-258-CI" in reason
    assert CHART_TAG in reason
    assert CHART_ANNOUNCED in reason
    assert "a run would test a different build" in reason
    assert "re-pointed" in reason

    # An operator job takes the hub and the index, not the chart.
    operator_scan = scan_fixture(
        ["e2e-ocp-operator-nightly"],
        [],
        {("rhdh", "e2e-ocp-operator-nightly"): ("older", "SUCCESS")},
    )
    operator = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), operator_scan, preflight)
    assert operator["required"][0]["trigger"]["blocked"] is False


def test_plan_blocks_a_chart_tag_whose_version_annotation_disagrees():
    preflight = preflight_for(
        registry(
            manifests={
                ("rhdh/chart", "2.1-258-CI"): helm_manifest(CHART_TAG, version="2.1-257-CI"),
                ("rhdh/chart", CHART_ANNOUNCED): index_manifest(CHART_ANNOUNCED, [BUILD_IMAGE]),
                ("rhdh/chart", BUILD_IMAGE): build_manifest(BUILD_IMAGE),
            }
        )
    )
    assert preflight["chart"]["same_build"] is None
    assert "2.1-257-CI" in preflight["chart"]["same_build_note"]

    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), gap_scan(), preflight)

    assert report["required"][0]["trigger"]["blocked"] is True
    assert "2.1-257-CI" in report["required"][0]["trigger"]["blocked_reason"]


def test_plan_blocks_when_the_chart_tag_history_cannot_be_read():
    preflight = preflight_for(
        registry(
            manifests={
                ("rhdh/chart", "2.1-258-CI"): helm_manifest(CHART_TAG),
                ("rhdh/chart", CHART_ANNOUNCED): index_manifest(CHART_ANNOUNCED, [BUILD_IMAGE]),
                ("rhdh/chart", BUILD_IMAGE): build_manifest(BUILD_IMAGE),
            },
            unreadable_history=[("rhdh/chart", "2.1-258-CI")],
        )
    )
    assert preflight["chart"]["same_build"] is None
    assert "could not be read" in preflight["chart"]["same_build_note"]

    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), gap_scan(), preflight)

    assert report["required"][0]["trigger"]["blocked"] is True
    assert "could not be read" in report["required"][0]["trigger"]["blocked_reason"]


def test_an_unmoved_build_tag_proves_the_chart_when_the_announced_digest_is_gone():
    preflight = preflight_for(
        registry(manifests={("rhdh/chart", "2.1-258-CI"): helm_manifest(CHART_TAG)})
    )

    assert preflight["chart"]["state"] == "mismatch"
    assert preflight["chart"]["same_build"] == "unmoved-build-tag"

    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), gap_scan(), preflight)

    assert report["required"][0]["trigger"]["blocked"] is False


@pytest.mark.parametrize("state", ["unknown", None])
def test_an_unverifiable_pin_blocks_with_a_re_run_preflight_reason(state):
    preflight = preflight_for(repushed_index())
    if state is None:
        preflight["components"].pop("catalog-index")
    else:
        preflight["components"]["catalog-index"]["state"] = state

    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), gap_scan(), preflight)
    reason = report["required"][0]["trigger"]["blocked_reason"]

    assert report["required"][0]["trigger"]["blocked"] is True
    assert "could not be verified" in reason
    assert "re-run preflight" in reason
    assert "a run would test a different build" not in reason


def test_an_overlay_trigger_ignores_a_moved_hub_tag_it_never_pins():
    preflight = preflight_for(
        registry(
            manifests={
                ("rhdh/rhdh-hub-rhel10", "2.1-169"): index_manifest(HUB_MOVED, [HUB_CHILD]),
                ("rhdh/rhdh-hub-rhel10", HUB_MOVED): index_manifest(HUB_MOVED, [HUB_CHILD]),
            }
        )
    )
    assert preflight["components"]["hub"]["state"] == "tag-moved"

    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), gap_scan(), preflight)
    by_repo = {row["repo"]: row for row in report["required"]}

    rhdh = by_repo[RC.RHDH_REPO]["trigger"]
    assert rhdh["blocked"] is True
    assert "2.1-169" in rhdh["blocked_reason"]
    assert by_repo[RC.OVERLAY_REPO]["trigger"]["blocked"] is False


def test_plan_without_preflight_marks_every_trigger_unchecked():
    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), gap_scan())

    assert report["required"]
    for row in report["required"]:
        assert row["trigger"]["blocked"] is False
        assert RC.UNCHECKED_WARNING in row["trigger"]["warnings"]


def test_a_pruned_tag_blocks_the_trigger_that_pins_it():
    preflight = preflight_for(
        registry(
            remove=[
                ("rhdh/plugin-catalog-index", "2.1-134"),
                ("rhdh/plugin-catalog-index", INDEX_ANNOUNCED),
            ]
        )
    )
    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), gap_scan(), preflight)

    for row in report["required"]:
        assert row["trigger"]["blocked"] is True
        assert "pruned" in row["trigger"]["blocked_reason"]
        assert "cannot be shown to exist" in row["trigger"]["blocked_reason"]


def test_a_preflight_for_another_candidate_blocks_the_trigger():
    preflight = preflight_for(repushed_index())
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    announcement["components"]["catalog-index"]["digest"] = INDEX_REPUSHED

    report = RC.plan(announcement, gap_scan(), preflight)

    reason = report["required"][0]["trigger"]["blocked_reason"]
    assert report["required"][0]["trigger"]["blocked"] is True
    assert INDEX_REPUSHED in reason
    assert INDEX_ANNOUNCED in reason
    assert "re-run preflight" in reason


def test_a_preflight_for_another_hub_tag_blocks_the_trigger():
    preflight = preflight_for(repushed_index())
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    announcement["components"]["hub"]["tag"] = "2.1-170"

    report = RC.plan(announcement, gap_scan(), preflight)

    reason = report["required"][0]["trigger"]["blocked_reason"]
    assert report["required"][0]["trigger"]["blocked"] is True
    assert "2.1-170" in reason
    assert "2.1-169" in reason
    assert "re-run preflight" in reason


# --- Plan: the full job table ---


def test_plan_lists_every_configured_job_and_only_the_core_ones_are_relevant():
    scan = scan_fixture(
        Z_RHDH, Z_OVERLAYS, {("rhdh", "e2e-gke-helm-nightly"): ("older", "SUCCESS")}
    )
    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), scan)
    jobs = {(job["repo"], job["name"]): job for job in report["jobs"]}

    assert len(report["jobs"]) == len(Z_RHDH) + len(Z_OVERLAYS)
    assert all(
        set(job)
        == {
            "repo",
            "name",
            "relevant",
            "group",
            "status",
            "verdict",
            "result",
            "url",
            "running",
        }
        for job in report["jobs"]
    )
    gke = jobs[(RC.RHDH_REPO, "e2e-gke-helm-nightly")]
    assert gke["relevant"] is False
    assert gke["status"] == "missing"
    assert gke["verdict"] == "older"
    assert gke["result"] == "SUCCESS"
    assert gke["url"].endswith("e2e-gke-helm-nightly")
    for informational in (
        "e2e-osd-gcp-helm-nightly",
        "e2e-ocp-v4-18-helm-nightly",
        "e2e-ocp-v5-0-helm-nightly",
        "e2e-ocp-helm-fips-nightly",
    ):
        assert jobs[(RC.RHDH_REPO, informational)]["relevant"] is False
    assert jobs[(RC.RHDH_REPO, "e2e-aks-helm-nightly")]["group"] == "k8s-helm"
    assert jobs[(RC.RHDH_REPO, "e2e-eks-operator-nightly")]["group"] == "k8s-operator"
    assert jobs[(RC.RHDH_REPO, "e2e-ocp-helm-nightly")]["group"] is None
    assert jobs[(RC.OVERLAY_REPO, "e2e-ocp-operator-nightly")]["relevant"] is True
    # Every required job passed, so an informational older run cannot fail the plan.
    assert report["ok"] is True


def test_y_stream_marks_every_configured_job_relevant():
    scan = scan_fixture(Z_RHDH, Z_OVERLAYS)
    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_210), scan)

    assert report["kind"] == "y-stream"
    assert report["jobs"]
    assert all(job["relevant"] for job in report["jobs"])
    assert report["ok"] is True


def test_plan_table_marks_informational_rows_and_hides_blocked_commands():
    preflight = preflight_for(
        registry(
            manifests={
                ("rhdh/rhdh-hub-rhel10", "2.1-169"): index_manifest(HUB_MOVED, [HUB_CHILD]),
                ("rhdh/rhdh-hub-rhel10", HUB_MOVED): index_manifest(HUB_MOVED, [HUB_CHILD]),
            }
        )
    )
    scan = scan_fixture(
        Z_RHDH, Z_OVERLAYS, {("rhdh", "e2e-ocp-helm-nightly"): ("older", "SUCCESS")}
    )
    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), scan, preflight)
    table = RC.render_plan_table(report)

    assert "| Relevant |" in table
    assert "no · informational" in table
    assert "rhdh/e2e-gke-helm-nightly" in table
    assert "⛔ blocked" in table
    assert "/rhdh-prow-trigger" not in table


def test_plan_table_shows_the_unchecked_warning_once():
    table = RC.render_plan_table(RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), gap_scan()))

    assert table.count(RC.UNCHECKED_WARNING) == 1
    assert "/rhdh-prow-trigger" in table


def test_plan_table_never_marks_an_informational_run_as_missing():
    scan = scan_fixture(
        Z_RHDH, Z_OVERLAYS, {("rhdh", "e2e-gke-helm-nightly"): ("older", "SUCCESS")}
    )
    table = RC.render_plan_table(RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), scan))

    line = next(line for line in table.splitlines() if "e2e-gke-helm-nightly" in line)
    assert "⛔" not in line
    assert "ℹ️ informational" in line
    assert "older (SUCCESS)" in line


def test_plan_table_marks_a_run_still_in_flight():
    scan = gap_scan()
    pending = {
        "id": "2",
        "started": "2026-12-17T14:00:00Z",
        "result": "PENDING",
        "url": "https://prow.example/pending",
        "short": "e2e-ocp-helm-nightly",
        "verdict": "running",
        "components": {},
        "overrides": {},
    }
    scan["jobs"][0]["runs"].append(pending)
    scan["jobs"][0]["running"] = pending
    report = RC.plan(RC.parse_announcement(ANNOUNCEMENT_211), scan)

    assert "⏳ in flight https://prow.example/pending" in RC.render_plan_table(report)
    job = next(job for job in report["jobs"] if job["name"] == "e2e-ocp-helm-nightly")
    assert job["running"] is pending


# --- Smoke inputs ---


def test_smoke_inputs_takes_the_index_tag_from_the_index_line():
    values = RC.smoke_inputs(RC.parse_announcement(ANNOUNCEMENT_211))

    assert values["MODE"] == "rc"
    assert values["STREAM"] == "2.1"
    assert values["TARGET_VER"] == "2.1.1"
    assert values["TARGET_CHART"] == "2.1-258-CI"
    assert values["CHART_REF"] == "oci://quay.io/rhdh/chart"
    assert values["INDEX_TAG"] == "quay.io/rhdh/plugin-catalog-index:2.1-134"
    assert values["INDEX_DIGEST"] == INDEX_ANNOUNCED
    assert values["HUB_DIGEST"] == HUB_DIGEST
    # This announcement lists no operator images, so the smoke cannot pass that chain.
    assert values["OPERATOR_DIGEST"] is None
    assert values["BUNDLE_DIGEST"] is None
    assert any("OPERATOR_DIGEST" in note for note in values["NOTES"])
    assert values["PREV_GA"] == "2.1.0"
    assert values["NEXT_STREAM"] is None
    assert values["NEXT_GA"] is None
    # The index and the chart are built separately: 2.1-134 is not the chart's 2.1-258.
    assert "258" not in values["INDEX_TAG"]
    assert values["NOTES"]


def test_smoke_inputs_for_the_first_ga_of_a_stream_has_no_previous_ga():
    values = RC.smoke_inputs(RC.parse_announcement(ANNOUNCEMENT_210))

    assert values["TARGET_VER"] == "2.1.0"
    assert values["PREV_GA"] is None
    assert len(values["NOTES"]) >= 2


def test_smoke_inputs_passes_the_announced_operator_digests():
    operator = "sha256:" + "d" * 64
    bundle = "sha256:" + "e" * 64
    announcement = RC.parse_announcement(
        ANNOUNCEMENT_211.replace(
            "./install.sh",
            f"quay.io/rhdh/rhdh-rhel10-operator@{operator} (2.1-90)\n"
            f"quay.io/rhdh/rhdh-operator-bundle@{bundle} (2.1-95)\n./install.sh",
        )
    )

    values = RC.smoke_inputs(announcement)

    assert values["OPERATOR_DIGEST"] == operator
    assert values["BUNDLE_DIGEST"] == bundle
    assert not any("OPERATOR_DIGEST" in note for note in values["NOTES"])


def test_smoke_inputs_adds_the_ci_suffix_to_a_bare_chart_build():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    announcement["chart"]["version"] = "2.1-258"

    assert RC.smoke_inputs(announcement)["TARGET_CHART"] == "2.1-258-CI"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda announcement: announcement["chart"].__setitem__("version", "2.1-258; rm -rf /"),
        lambda announcement: announcement["components"]["catalog-index"].__setitem__(
            "tag", "2.1-134; rm -rf /"
        ),
        lambda announcement: announcement["components"]["catalog-index"].__setitem__(
            "digest", "sha256:nothex"
        ),
        lambda announcement: announcement["components"]["catalog-index"].__setitem__(
            "repository", None
        ),
        lambda announcement: announcement.__setitem__("chart", None),
        lambda announcement: announcement["components"]["hub"].__setitem__("digest", None),
        lambda announcement: announcement["components"].__setitem__(
            "operator", {"digest": "sha256:nothex"}
        ),
    ],
)
def test_smoke_inputs_refuses_a_value_that_is_not_a_build(mutate):
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    mutate(announcement)

    with pytest.raises(RC.RcVerifyError):
        RC.smoke_inputs(announcement)


def test_smoke_env_quotes_every_value_and_keeps_the_notes():
    values = RC.smoke_inputs(RC.parse_announcement(ANNOUNCEMENT_211))
    assignments = {}
    notes = []
    for line in RC.render_smoke_env(values).splitlines():
        if line.startswith("# "):
            notes.append(line[2:])
            continue
        key, _, raw = line.partition("=")
        assignments[key] = shlex.split(raw)[0] if raw else ""

    assert all(key.isupper() for key in assignments)
    assert assignments["MODE"] == "rc"
    assert assignments["INDEX_DIGEST"] == INDEX_ANNOUNCED
    assert assignments["NEXT_GA"] == ""
    assert notes == values["NOTES"]


# --- CLI wiring ---


def test_smoke_inputs_cli_prints_env(tmp_path, capsys):
    path = tmp_path / "rc.json"
    path.write_text(json.dumps(RC.parse_announcement(ANNOUNCEMENT_211)))

    code = RC.main(["smoke-inputs", "--announcement", str(path), "--format", "env"])

    assert code == 0
    output = capsys.readouterr().out
    assert output.startswith("MODE=rc\n")
    assert "PREV_GA=2.1.0" in output


def test_plan_cli_accepts_a_preflight_file(tmp_path, capsys):
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    scan = gap_scan()
    preflight = preflight_for(repushed_index())
    for name, payload in (
        ("announcement.json", announcement),
        ("scan.json", scan),
        ("preflight.json", preflight),
    ):
        (tmp_path / name).write_text(json.dumps(payload))

    code = RC.main(
        [
            "plan",
            "--announcement",
            str(tmp_path / "announcement.json"),
            "--scan",
            str(tmp_path / "scan.json"),
            "--preflight",
            str(tmp_path / "preflight.json"),
        ]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    trigger = report["required"][0]["trigger"]
    assert trigger["blocked"] is False
    assert f"quay.io/rhdh/plugin-catalog-index@{INDEX_ANNOUNCED}" in trigger["args"]
    assert report["ok"] is False
    assert report["open"]


def test_a_tagless_hub_pins_nothing_a_tagless_index_pins_its_digest_and_smoke_refuses():
    announcement = RC.parse_announcement(ANNOUNCEMENT_TAGLESS_CORE)

    assert announcement["complete"] is False
    assert any("hub" in item and "tag" in item for item in announcement["missing"])
    assert any("catalog-index" in item and "tag" in item for item in announcement["missing"])

    requirement = {
        "name": "e2e-ocp-helm-nightly",
        "members": ["e2e-ocp-helm-nightly"],
        "default": "e2e-ocp-helm-nightly",
        "repo": RC.RHDH_REPO,
        "repo_key": "rhdh",
        "group": False,
    }
    trigger = RC.trigger_inputs(announcement, requirement, "e2e-ocp-helm-nightly")
    assert "--tag" not in trigger["args"]
    index = announcement["components"]["catalog-index"]
    assert trigger["args"][trigger["args"].index("--catalog-index-image") + 1] == (
        f"quay.io/rhdh/plugin-catalog-index@{index['digest']}"
    )
    with pytest.raises(RC.RcVerifyError):
        RC.smoke_inputs(announcement)


def test_a_hand_built_announcement_without_a_completeness_report_is_refused(tmp_path, capsys):
    path = tmp_path / "rc.json"
    path.write_text(json.dumps({"version": "2.1.1", "stream": "2.1"}))

    code = RC.main(["preflight", "--announcement", str(path)])

    assert code == 2
    assert "completeness" in capsys.readouterr().err.lower()
