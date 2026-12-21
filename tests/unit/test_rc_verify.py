"""Offline behavior tests for the RC verification script.

Every fixture here was copied from a real announcement, Prow step log, or
GitHub comment. Nothing in this file reaches the network: the module's HTTP and
subprocess entry points are replaced with failures, so a new call site cannot
sneak in unnoticed.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import tarfile
import urllib.request
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = PROJECT_ROOT / "skills" / "release" / "rhdh-rc-verify" / "scripts" / "rc_verify.py"
SPEC = importlib.util.spec_from_file_location("rc_verify", SCRIPT)
assert SPEC and SPEC.loader
RC = importlib.util.module_from_spec(SPEC)
sys.modules["rc_verify"] = RC
SPEC.loader.exec_module(RC)

HUB_DIGEST = "sha256:65985a0773ecfeb4d93aeb854278ce8198e0da15ad5c5f8a74629907b82dacbf"
HUB_CHILD = "sha256:aa4bb928a4f0a66afd472ea27e2b3a520f59f22340abb4d35831ad3a91a57309"
INDEX_DIGEST = "sha256:b343353bda82e7cb8e523e1b1e82711f7c7608866f96a62a1640f370af44f36a"
INDEX_CHILD = "sha256:68a14386ea81d7a89b31c4575915f8c0b9655bb986004f28dc36b0d8017169dd"
OPERATOR_DIGEST = "sha256:4d16cb3312fa481348f4873c7ad475e1e0b5ea9bc1a466c2a6aabf8001f077eb"
BUNDLE_DIGEST = "sha256:e8072148a3e35614a49be828bba2791144458a0e7e32f13136b56d040385bc7e"
MUST_GATHER_DIGEST = "sha256:88acc7278f4c5c3bbafab25b5f4190ed56335c6c4cdd2c6fac2dadc554820e6c"

ANNOUNCEMENT_211 = f"""\
*:announcement: 2.1.1 RC1 is available + ready for testing :announcement:* :quay: *Quay Images:*```\
quay.io/rhdh/rhdh-must-gather-rhel10@sha256:88acc7278f4c5c3bbafab25b5f4190ed56335c6c4cdd2c6fac2dadc554820e6c (2.1-75)
quay.io/rhdh/rhdh-hub-rhel10@{HUB_DIGEST} (2.1-169)
quay.io/rhdh/rhdh-operator-bundle@{BUNDLE_DIGEST} (2.1-205)
quay.io/rhdh/rhdh-rhel10-operator@{OPERATOR_DIGEST} (2.1-166)
quay.io/rhdh/chart@sha256:56938625b1be2ddc266876cdcd27b8d8c2302144a3a3d05d66b7144abbdfd2f7 (2.1-258)
quay.io/rhdh/plugin-catalog-index@{INDEX_DIGEST} (2.1-134)
``` :red-hat: *RHEC Images:*```registry.redhat.io/rhel10/postgresql-18@sha256:\
1aa5c1c0d1d61ac7b68f38071d7da7bae669a36348446abd8e148798bb4351d3 (10.3-1797378773)
catalog.redhat.com/en/software/containers/openshift-serverless-1/logic-operator-bundle/6614edda (logic-operator.v1.39.3)
``` :helm-3707: *Helm Chart Installation:*```cd /tmp; curl -sSLO \
https://raw.githubusercontent.com/redhat-developer/rhdh-chart/refs/heads/release-2.1/.rhdh/scripts/install.sh
./install.sh 2.1-258-CI --namespace rhdh-2-1-1-rc1``` :operator: *Operator Installation:* \
https://github.com/redhat-developer/rhdh-operator/blob/release-2.1/.rhdh/docs/installing-ci-builds.adoc
"""

ANNOUNCEMENT_1109 = f"""\
_RC 1.10.9 is available_
*Quay Images:*
quay.io/rhdh/rhdh-hub-rhel9@sha256:6a1b1c0d1e2f3a4b5c6d7e8f90112233445566778899aabbccddeeff00112233 (1.10-253)
quay.io/rhdh/rhdh-rhel9-operator@sha256:1111222233334444555566667777888899990000111122223333444455556666 (1.10-214)
quay.io/rhdh/plugin-catalog-index@{INDEX_DIGEST} (1.10-140)
<https://raw.githubusercontent.com/redhat-developer/rhdh-chart/refs/heads/release-1.10/.rhdh/scripts/install.sh>
./install.sh 1.10-253-CI --namespace rhdh-1-10-9-rc2
"""

DIGEST_SETS = {
    "hub": [HUB_DIGEST, HUB_CHILD],
    "catalog-index": [INDEX_DIGEST, INDEX_CHILD],
    "operator": [OPERATOR_DIGEST],
    "operator-bundle": [BUNDLE_DIGEST],
}

HELM_LOG = f"""\
TAG_NAME: 2.1
Using image: quay.io/rhdh/rhdh-hub-rhel10:2.1, with digest: {HUB_DIGEST}
[2026-12-17T02:37:03Z] \u2139 Using CATALOG_INDEX_IMAGE: quay.io/rhdh/plugin-catalog-index:2.1
[runtime] Pinned application quay.io/rhdh/rhdh-hub-rhel10@{HUB_CHILD} and catalog \
quay.io/rhdh/plugin-catalog-index@{INDEX_CHILD}
$ helm upgrade -i rhdh -n showcase-runtime oci://quay.io/rhdh/chart --version 2.1-256-CI -f values.yaml
  (stderr) Pulled: quay.io/rhdh/chart:2.1-256-CI
"""

OPERATOR_LOG = f"""\
Using image: quay.io/rhdh/rhdh-hub-rhel10:2.1, with digest: {HUB_DIGEST}
[2026-12-17T04:09:51Z] \u2139 Using CATALOG_INDEX_IMAGE: quay.io/rhdh/plugin-catalog-index:2.1
[2026-12-17T04:12:23Z] \u2139 Overriding RELATED_IMAGE_backstage in \
clusterserviceversion.operators.coreos.com/rhdh-operator.v2.1.1 with 'quay.io/rhdh/rhdh-hub-rhel10:2.1'
"""

OPERATOR_CONTRACT_LOG = f"""\
Using image: quay.io/rhdh/rhdh-hub-rhel10:2.1, with digest: {HUB_DIGEST}
RHDH operator install: operator=registry.redhat.io/rhdh/rhdh-rhel10-operator@{OPERATOR_DIGEST}
RHDH operator install: bundle=quay.io/rhdh/rhdh-operator-bundle@{BUNDLE_DIGEST}
"""


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """No test may reach the network or run a native CLI."""

    def unexpected_io(*_args, **_kwargs):
        pytest.fail("Unexpected network or subprocess access")

    monkeypatch.setattr(RC.OPENER, "open", unexpected_io)
    monkeypatch.setattr(RC.subprocess, "run", unexpected_io)


def build_lookup(mapping: dict):
    """A digest -> build number lookup that answers only from the given mapping."""

    def lookup(repository, digest, stream):  # noqa: ARG001 - signature is the contract
        return mapping.get(digest)

    return lookup


def tag_resolver(mapping: dict):
    """Resolve a floating tag through a fixed history, keyed by repository."""

    def resolve(repository, tag, moment, precise, window):
        history = mapping.get(repository)
        if history is None:
            return None
        result = RC.tag_history_digest(history, tag, moment, precise, window)
        return result.get("digest") if result["state"] == "resolved" else None

    return resolve


def window(start: str = "2026-12-17T02:30:00Z", end: str = "2026-12-17T04:30:00Z"):
    return (RC._parse_time(start), RC._parse_time(end))


def classify(
    log: str,
    result: str = "SUCCESS",
    repo_key: str = "rhdh",
    job="e2e-ocp-helm-nightly",
    resolver=None,
    run_window=None,
):
    parsed = RC.parse_step_log(log)
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    components = RC.classify_components(
        parsed["observations"],
        announcement,
        DIGEST_SETS,
        build_lookup({}),
        resolver,
        run_window,
    )
    required = RC.required_components(repo_key, job)
    return components, RC.run_verdict(components, required, result)


def test_parse_reads_every_component_chart_and_namespace():
    parsed = RC.parse_announcement(ANNOUNCEMENT_211)

    assert parsed["version"] == "2.1.1"
    assert parsed["stream"] == "2.1"
    assert parsed["kind"] == "z-stream"
    assert parsed["rc"] == 1
    assert parsed["branch"] == "release-2.1"
    assert parsed["components"]["hub"]["tag"] == "2.1-169"
    assert parsed["components"]["hub"]["digest"] == HUB_DIGEST
    assert parsed["components"]["catalog-index"]["tag"] == "2.1-134"
    assert parsed["components"]["operator"]["repository"] == "rhdh/rhdh-rhel10-operator"
    assert parsed["components"]["operator-bundle"]["tag"] == "2.1-205"
    assert parsed["components"]["must-gather"]["tag"] == "2.1-75"
    assert parsed["chart"]["version"] == "2.1-258-CI"
    assert parsed["chart"]["namespace"] == "rhdh-2-1-1-rc1"
    assert parsed["chart"]["digest"].startswith("sha256:5693")
    # RHEC images are recorded but never treated as an RC component.
    assert {image["repository"] for image in parsed["rhec_images"]} == {
        "rhel10/postgresql-18",
        "en/software/containers/openshift-serverless-1/logic-operator-bundle/6614edda",
    }


def test_parse_handles_the_1_10_header_and_a_chart_only_in_install_sh():
    parsed = RC.parse_announcement(ANNOUNCEMENT_1109)

    assert parsed["version"] == "1.10.9"
    assert parsed["kind"] == "z-stream"
    assert parsed["branch"] == "release-1.10"
    # The 1.10 headline carries no RC ordinal; guessing one would be inventing.
    assert parsed["rc"] is None
    assert parsed["components"]["hub"]["repository"] == "rhdh/rhdh-hub-rhel9"
    assert parsed["chart"]["version"] == "1.10-253-CI"
    assert parsed["chart"]["digest"] is None
    assert parsed["chart"]["namespace"] == "rhdh-1-10-9-rc2"


@pytest.mark.parametrize(
    "header,version,rc,kind",
    [
        ("RC3 2.1.0 is available + ready for testing", "2.1.0", 3, "y-stream"),
        ("2.1.0 RC4 is available", "2.1.0", 4, "y-stream"),
        ("RC 2.1.0 is available for testing", "2.1.0", None, "y-stream"),
        (
            "*:announcement: 2.1.1 RC1 is available + ready for testing :announcement:*",
            "2.1.1",
            1,
            "z-stream",
        ),
    ],
)
def test_parse_reads_every_header_variant(header, version, rc, kind):
    parsed = RC.parse_announcement(f"{header}\nquay.io/rhdh/rhdh-hub-rhel10@{HUB_DIGEST} (2.1-9)\n")

    assert parsed["version"] == version
    assert parsed["rc"] == rc
    assert parsed["kind"] == kind


def test_parse_refuses_text_without_a_version():
    with pytest.raises(RC.RcVerifyError):
        RC.parse_announcement("the build is ready, see the thread")


def test_log_evidence_covers_digests_tags_chart_and_operator_contract():
    parsed = RC.parse_step_log(OPERATOR_CONTRACT_LOG)

    values = {(item["component"], item["kind"], item["value"]) for item in parsed["observations"]}
    assert ("hub", "digest", HUB_DIGEST) in values
    assert ("operator", "digest", OPERATOR_DIGEST) in values
    assert ("operator", "digest", BUNDLE_DIGEST) in values


def test_parse_step_log_keeps_the_floating_catalog_index_tag_as_a_tag():
    parsed = RC.parse_step_log(HELM_LOG)

    kinds = {(item["component"], item["kind"], item["value"]) for item in parsed["observations"]}
    assert ("catalog-index", "tag", "2.1") in kinds
    assert ("catalog-index", "digest", INDEX_CHILD) in kinds
    assert ("chart", "version", "2.1-256-CI") in kinds


def test_run_that_pulled_the_rc_everywhere_is_rc():
    log = (
        f"Using image: quay.io/rhdh/rhdh-hub-rhel10:2.1, with digest: {HUB_DIGEST}\n"
        f"[runtime] Pinned application quay.io/rhdh/rhdh-hub-rhel10@{HUB_CHILD} and catalog "
        f"quay.io/rhdh/plugin-catalog-index@{INDEX_DIGEST}\n"
        "oci://quay.io/rhdh/chart --version 2.1-258-CI\n"
    )
    components, verdict = classify(log)

    assert {name: entry["state"] for name, entry in components.items()} == {
        "hub": "rc",
        "catalog-index": "rc",
        "chart": "rc",
    }
    assert verdict == "rc"


def test_child_digest_of_the_announced_manifest_counts_as_rc():
    components, verdict = classify(HELM_LOG)

    assert components["hub"]["state"] == "rc"
    assert components["catalog-index"]["state"] == "rc"


def test_previous_chart_with_the_rc_images_is_partial():
    components, verdict = classify(HELM_LOG)

    assert components["chart"]["state"] == "older"
    assert verdict == "partial"


def test_a_run_on_newer_builds_is_newer():
    log = (
        "Using image: quay.io/rhdh/rhdh-hub-rhel10:2.1, with digest: "
        "sha256:1111111111111111111111111111111111111111111111111111111111111111\n"
        "oci://quay.io/rhdh/chart --version 2.1-259-CI\n"
        "Using CATALOG_INDEX_IMAGE: quay.io/rhdh/plugin-catalog-index:2.1-140\n"
    )
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    components = RC.classify_components(
        RC.parse_step_log(log)["observations"],
        announcement,
        DIGEST_SETS,
        build_lookup({"sha256:" + "1" * 64: 170}),
    )

    assert components["hub"]["state"] == "newer"
    assert components["chart"]["state"] == "newer"
    assert RC.run_verdict(components, ("hub", "catalog-index", "chart"), "SUCCESS") == "newer"


def test_a_newer_build_with_a_missing_component_is_partial_not_newer():
    """A complete picture is what makes newer/older meaningful."""
    log = (
        "Using image: quay.io/rhdh/rhdh-hub-rhel10:2.1, with digest: "
        "sha256:1111111111111111111111111111111111111111111111111111111111111111\n"
        "oci://quay.io/rhdh/chart --version 2.1-259-CI\n"
    )
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    components = RC.classify_components(
        RC.parse_step_log(log)["observations"],
        announcement,
        DIGEST_SETS,
        build_lookup({"sha256:" + "1" * 64: 170}),
    )

    assert RC.run_verdict(components, ("hub", "catalog-index", "chart"), "SUCCESS") == "partial"
    assert RC.run_verdict(components, ("hub", "chart"), "SUCCESS") == "newer"


def test_a_run_on_older_builds_is_older():
    log = (
        "Using image: quay.io/rhdh/rhdh-hub-rhel10:2.1, with digest: "
        "sha256:2222222222222222222222222222222222222222222222222222222222222222\n"
        "oci://quay.io/rhdh/chart --version 2.1-250-CI\n"
        "Using CATALOG_INDEX_IMAGE: quay.io/rhdh/plugin-catalog-index:2.1-120\n"
    )
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    components = RC.classify_components(
        RC.parse_step_log(log)["observations"],
        announcement,
        DIGEST_SETS,
        build_lookup({"sha256:" + "2" * 64: 160}),
    )

    assert components["hub"]["state"] == "older"
    assert components["chart"]["state"] == "older"
    assert RC.run_verdict(components, ("hub", "catalog-index", "chart"), "SUCCESS") == "older"


def test_operator_job_without_the_new_log_contract_is_partial():
    components, verdict = classify(OPERATOR_LOG, repo_key="rhdh", job="e2e-ocp-operator-nightly")

    assert "operator" not in components
    assert verdict == "partial"


def test_operator_job_with_the_log_contract_proves_the_operator_component():
    components, verdict = classify(
        OPERATOR_CONTRACT_LOG, repo_key="rhdh", job="e2e-ocp-operator-nightly"
    )

    assert components["operator"]["state"] == "rc"
    # The catalog index is still unproven in this log, so the run is partial.
    assert verdict == "partial"


def test_operator_evidence_is_read_from_the_pinned_csv_as_a_hint_only():
    parsed = RC.parse_step_log(OPERATOR_LOG)

    assert parsed["operator_csv"] == "2.1.1"
    assert parsed["observations"]


def test_overlays_run_needs_the_chart_and_the_index():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    components = RC.classify_components(
        RC.parse_step_log("Pulled: quay.io/rhdh/chart:2.1-258-CI\n")["observations"],
        announcement,
        DIGEST_SETS,
        build_lookup({}),
    )
    assert (
        RC.run_verdict(
            components, RC.required_components("overlays", "e2e-ocp-helm-nightly"), "SUCCESS"
        )
        == "partial"
    )


def test_overrides_are_evidence_for_a_run_without_a_log():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    overrides = {
        "MULTISTAGE_PARAM_OVERRIDE_TAG_NAME": "2.1-169",
        "MULTISTAGE_PARAM_OVERRIDE_CHART_VERSION": "2.1-258-CI",
        "MULTISTAGE_PARAM_OVERRIDE_CATALOG_INDEX_IMAGE": "quay.io/rhdh/plugin-catalog-index:2.1-134",
    }
    components = RC.classify_components(
        RC.observations_from_overrides(overrides), announcement, DIGEST_SETS, build_lookup({})
    )

    assert {name: entry["state"] for name, entry in components.items()} == {
        "hub": "rc",
        "chart": "rc",
        "catalog-index": "rc",
    }


def test_pending_run_is_running_whatever_it_has_proven():
    components, verdict = classify(HELM_LOG, result="PENDING")

    assert verdict == "running"
    assert components["chart"]["state"] == "older"


def test_a_run_with_no_evidence_is_unverified():
    assert classify("nothing to see here\n")[1] == "unverified"


def test_overrides_are_read_from_the_prowjob_spec():
    prowjob = {
        "spec": {
            "pod_spec": {
                "containers": [
                    {
                        "env": [
                            {"name": "HTTP_SERVER_IP", "valueFrom": {"fieldRef": {}}},
                            {
                                "name": "MULTISTAGE_PARAM_OVERRIDE_CATALOG_INDEX_IMAGE",
                                "value": "quay.io/rhdh/plugin-catalog-index:2.1-134",
                            },
                        ]
                    }
                ]
            }
        }
    }

    assert RC.overrides_from_prowjob(prowjob) == {
        "MULTISTAGE_PARAM_OVERRIDE_CATALOG_INDEX_IMAGE": "quay.io/rhdh/plugin-catalog-index:2.1-134"
    }


def test_y_stream_requires_every_configured_nightly():
    configured = {
        "rhdh": ["e2e-ocp-helm-nightly", "e2e-aks-helm-nightly", "e2e-ocp-v4-20-helm-nightly"],
        "overlays": ["e2e-ocp-helm-nightly"],
    }
    requirements = RC.required_jobs("y-stream", configured)

    assert [item["name"] for item in requirements] == [
        "e2e-ocp-helm-nightly",
        "e2e-aks-helm-nightly",
        "e2e-ocp-v4-20-helm-nightly",
        "e2e-ocp-helm-nightly",
    ]
    assert {item["repo"] for item in requirements} == {
        "redhat-developer/rhdh",
        "redhat-developer/rhdh-plugin-export-overlays",
    }
    assert not any(item["group"] for item in requirements)


def test_z_stream_requires_the_chains_and_one_managed_kubernetes_run():
    configured = {
        "rhdh": [
            "e2e-ocp-helm-nightly",
            "e2e-ocp-operator-nightly",
            "e2e-ocp-helm-upgrade-nightly",
            "e2e-aks-helm-nightly",
            "e2e-eks-helm-nightly",
            "e2e-aks-operator-nightly",
            "e2e-eks-operator-nightly",
            "e2e-ocp-v4-22-fips-helm-nightly",
        ],
        "overlays": ["e2e-ocp-helm-nightly", "e2e-ocp-operator-nightly"],
    }
    requirements = RC.required_jobs("z-stream", configured)
    by_name = {item["name"]: item for item in requirements}

    rhdh_names = [item["name"] for item in requirements if item["repo_key"] == "rhdh"]
    assert rhdh_names == [
        "e2e-ocp-helm-nightly",
        "e2e-ocp-operator-nightly",
        "e2e-ocp-helm-upgrade-nightly",
        "k8s-helm",
        "k8s-operator",
    ]
    assert by_name["k8s-helm"]["members"] == ["e2e-aks-helm-nightly", "e2e-eks-helm-nightly"]
    assert by_name["k8s-helm"]["default"] == "e2e-aks-helm-nightly"
    assert by_name["k8s-operator"]["default"] == "e2e-eks-operator-nightly"
    overlay_names = [item["name"] for item in requirements if item["repo_key"] == "overlays"]
    assert overlay_names == ["e2e-ocp-helm-nightly", "e2e-ocp-operator-nightly"]
    # The versioned and FIPS OCP entries are y-stream coverage, not z-stream.
    assert "e2e-ocp-v4-22-fips-helm-nightly" not in by_name


def test_a_group_shrinks_to_the_members_the_branch_still_configures():
    configured = {"rhdh": ["e2e-eks-operator-nightly"], "overlays": []}
    requirements = RC.required_jobs("z-stream", configured)

    assert len(requirements) == 1
    assert requirements[0]["members"] == ["e2e-eks-operator-nightly"]
    assert requirements[0]["default"] == "e2e-eks-operator-nightly"


def test_z_stream_skips_a_chain_the_branch_does_not_configure():
    configured = {"rhdh": ["e2e-ocp-helm-nightly"], "overlays": []}

    assert [item["name"] for item in RC.required_jobs("z-stream", configured)] == [
        "e2e-ocp-helm-nightly"
    ]


def scan_fixture(verdict="rc", result="SUCCESS", name="e2e-ocp-helm-nightly", repo="rhdh"):
    run = {
        "id": "1",
        "started": "2026-12-17T02:30:41Z",
        "result": result,
        "url": "https://prow.example/1",
        "short": name,
        "verdict": verdict,
        "components": {},
        "overrides": {},
    }
    return {
        "configured": {"rhdh": [name], "overlays": []},
        "jobs": [
            {
                "repo": RC.REPOS[repo],
                "repo_key": repo,
                "name": name,
                "runs": [run],
                "best_run": run,
                "verdict": verdict,
                "running": None,
            }
        ],
    }


def test_plan_marks_a_missing_required_job_with_trigger_inputs():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    report = RC.plan(announcement, scan_fixture(verdict="older"))

    row = report["required"][0]
    assert row["status"] == "missing"
    assert row["trigger"]["job"].endswith(
        "periodic-ci-redhat-developer-rhdh-release-2.1-e2e-ocp-helm-nightly"
    )
    assert "--image-repo rhdh/rhdh-hub-rhel10" in row["trigger"]["command"]
    assert "--tag 2.1-169" in row["trigger"]["command"]
    assert (
        f"--catalog-index-image quay.io/rhdh/plugin-catalog-index@{INDEX_DIGEST}"
        in row["trigger"]["command"]
    )
    assert "--chart-version 2.1-258-CI" in row["trigger"]["command"]
    assert not report["ok"]


def test_plan_accepts_an_rc_success():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    report = RC.plan(announcement, scan_fixture())

    assert report["required"][0]["status"] == "ok"
    assert report["ok"]
    assert report["gaps"] == []


def test_plan_reports_partial_only_separately_from_ok():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    report = RC.plan(announcement, scan_fixture(verdict="partial"))

    assert report["required"][0]["status"] == "partial-only"
    assert not report["ok"]


def test_plan_does_not_accept_an_rc_run_that_failed():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    report = RC.plan(announcement, scan_fixture(verdict="rc", result="FAILURE"))

    assert report["required"][0]["status"] == "missing"
    assert "FAILURE" in report["required"][0]["reason"]


def test_plan_mentions_a_run_still_in_flight():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    scan_report = scan_fixture(verdict="older")
    scan_report["jobs"][0]["runs"].append(
        {
            "id": "2",
            "started": "2026-12-17T14:00:00Z",
            "result": "PENDING",
            "url": "https://prow.example/2",
            "short": "e2e-ocp-helm-nightly",
            "verdict": "running",
            "components": {},
            "overrides": {},
        }
    )
    report = RC.plan(announcement, scan_report)

    assert "in flight" in report["required"][0]["reason"]
    assert "https://prow.example/2" in report["required"][0]["reason"]


def test_overlay_trigger_args_carry_only_the_catalog_index():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    requirement = {
        "name": "e2e-ocp-helm-nightly",
        "members": ["e2e-ocp-helm-nightly"],
        "default": "e2e-ocp-helm-nightly",
        "repo": RC.OVERLAY_REPO,
        "repo_key": "overlays",
        "group": False,
    }
    trigger = RC.trigger_inputs(announcement, requirement, "e2e-ocp-helm-nightly")

    assert trigger["args"] == [
        "--job",
        "periodic-ci-redhat-developer-rhdh-plugin-export-overlays-release-2.1-e2e-ocp-helm-nightly",
        "--catalog-index-image",
        f"quay.io/rhdh/plugin-catalog-index@{INDEX_DIGEST}",
    ]


def test_operator_trigger_omits_the_chart_and_says_why():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    requirement = {
        "name": "e2e-ocp-operator-nightly",
        "members": ["e2e-ocp-operator-nightly"],
        "default": "e2e-ocp-operator-nightly",
        "repo": RC.RHDH_REPO,
        "repo_key": "rhdh",
        "group": False,
    }
    trigger = RC.trigger_inputs(announcement, requirement, "e2e-ocp-operator-nightly")

    assert "--chart-version" not in trigger["command"]
    assert "--tag 2.1-169" in trigger["command"]
    assert "IIB" in trigger["note"]


def test_shared_cluster_jobs_are_flagged():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    requirement = {
        "name": "e2e-gke-helm-nightly",
        "members": ["e2e-gke-helm-nightly"],
        "default": "e2e-gke-helm-nightly",
        "repo": RC.RHDH_REPO,
        "repo_key": "rhdh",
        "group": False,
    }

    assert RC.trigger_inputs(announcement, requirement, "e2e-gke-helm-nightly")["shared_cluster"]
    assert (
        RC.trigger_inputs(announcement, requirement, "e2e-ocp-helm-nightly")["shared_cluster"]
        is False
    )


def test_release_sanity_comments_are_parsed_newest_first():
    comments = [
        {
            "created_at": "2026-12-01T00:00:00Z",
            "html_url": "https://github.com/old",
            "body": (
                "### Release plugin sanity: failed\n\n- Chart: `2.1-250-CI`\n"
                "- Image: `quay.io/rhdh/rhdh-hub-rhel10@sha256:" + "0" * 64 + "`\n"
                "- Catalog index: `quay.io/rhdh/plugin-catalog-index@sha256:" + "0" * 64 + "`\n"
            ),
        },
        {
            "created_at": "2026-12-17T13:58:34Z",
            "html_url": "https://github.com/new",
            "body": "/sanity 2.1-258-CI",
        },
        {
            "created_at": "2026-12-17T13:58:40Z",
            "html_url": "https://github.com/new",
            "body": (
                "### Release plugin sanity: passed\n\n- Chart: `2.1-258-CI`\n"
                f"- Image: `quay.io/rhdh/rhdh-hub-rhel10@{HUB_DIGEST}`\n"
                f"- Catalog index: `quay.io/rhdh/plugin-catalog-index@{INDEX_DIGEST}`\n"
                "- Plugins: 150 requested, 150 installed, 150 loaded\n"
            ),
        },
    ]
    results = RC.parse_release_sanity_comments(comments)

    assert [result["chart"] for result in results] == ["2.1-258-CI", "2.1-250-CI"]


def test_release_sanity_matches_the_newest_result_for_the_rc_chart():
    comments = [
        {
            "created_at": "2026-12-17T13:58:40Z",
            "html_url": "https://github.com/new",
            "body": (
                "### Release plugin sanity: passed\n\n- Chart: `2.1-258-CI`\n"
                f"- Image: `quay.io/rhdh/rhdh-hub-rhel10@{HUB_DIGEST}`\n"
                f"- Catalog index: `quay.io/rhdh/plugin-catalog-index@{INDEX_CHILD}`\n"
            ),
        }
    ]
    result = RC.release_sanity_result(
        RC.parse_release_sanity_comments(comments), "2.1-258-CI", DIGEST_SETS
    )

    assert result["status"] == "passed"
    assert result["image_matches"]
    assert result["catalog_index_matches"]


def test_release_sanity_reports_a_digest_that_is_not_the_rc():
    comments = [
        {
            "created_at": "2026-12-17T13:58:40Z",
            "html_url": "https://github.com/new",
            "body": (
                "### Release plugin sanity: passed\n\n- Chart: `2.1-258-CI`\n"
                f"- Image: `quay.io/rhdh/rhdh-hub-rhel10@sha256:{'9' * 64}`\n"
                f"- Catalog index: `quay.io/rhdh/plugin-catalog-index@{INDEX_DIGEST}`\n"
            ),
        }
    ]
    result = RC.release_sanity_result(
        RC.parse_release_sanity_comments(comments), "2.1-258-CI", DIGEST_SETS
    )

    assert result["status"] == "mismatch"


def test_release_sanity_without_a_result_comment_is_not_run():
    result = RC.release_sanity_result([], "2.1-258-CI", DIGEST_SETS)

    assert result["status"] == "not-run"


def test_catalog_index_sanity_log_yields_the_image_and_digest():
    log = (
        "sanity\tUNKNOWN STEP\t2026-12-17T04:04:53Z   IMAGE: "
        "quay.io/rhdh/plugin-catalog-index:next\n"
        "sanity\tUNKNOWN STEP\t2026-12-17T04:04:53Z Catalog index: "
        f"quay.io/rhdh/plugin-catalog-index{INDEX_DIGEST} @ {INDEX_DIGEST}\n"
    )
    parsed = RC.parse_catalog_index_sanity_log(log)

    assert parsed["digest"] == INDEX_DIGEST
    assert parsed["image"].startswith("quay.io/rhdh/plugin-catalog-index")
    assert "quay.io/rhdh/plugin-catalog-index:next" in parsed["images"]


def test_catalog_index_sanity_run_matching_the_rc_index_verifies():
    result = RC.catalog_index_sanity_result([{"digest": INDEX_CHILD, "images": []}], DIGEST_SETS)

    assert result["status"] == "verified"


def test_catalog_index_sanity_run_on_a_previous_index_is_not_a_proof():
    result = RC.catalog_index_sanity_result(
        [{"digest": "sha256:" + "0" * 64, "images": ["quay.io/rhdh/plugin-catalog-index:2.1-120"]}],
        DIGEST_SETS,
    )

    assert result["status"] == "image-only"


def test_catalog_index_sanity_with_no_runs_is_not_run():
    assert RC.catalog_index_sanity_result([], DIGEST_SETS)["status"] == "not-run"


def test_a_below_harness_stream_reports_the_harness_as_unavailable(monkeypatch):
    parsed = RC.parse_announcement(ANNOUNCEMENT_1109)
    monkeypatch.setattr(RC, "gh_available", lambda: True)

    report = RC.sanity(parsed, None)

    assert report["release_plugin_sanity"]["status"] == "unavailable"
    assert report["catalog_index_sanity"]["status"] == "unavailable"
    assert report["release_plugin_sanity"]["trigger"] is None


def test_missing_gh_is_unknown_not_a_guess(monkeypatch):
    parsed = RC.parse_announcement(ANNOUNCEMENT_211)
    monkeypatch.setattr(RC, "gh_available", lambda: False)

    report = RC.sanity(parsed, None)

    assert report["release_plugin_sanity"]["status"] == "unknown"
    assert report["catalog_index_sanity"]["status"] == "unknown"


def test_chart_values_are_read_from_the_2x_catalog_index_block():
    values = """\
image:
  registry: quay.io
  repository: rhdh/rhdh-hub-rhel10
catalogIndex:
  image:
    registry: quay.io
    repository: rhdh/plugin-catalog-index
    tag: ''
    digest: sha256:b343353bda82e7cb8e523e1b1e82711f7c7608866f96a62a1640f370af44f36a
  extraImages: []
replicaCount: 1
"""
    pinned = RC.parse_chart_catalog_index(values)

    assert pinned["digest"] == INDEX_DIGEST
    assert pinned["repository"] == "rhdh/plugin-catalog-index"


def test_chart_values_are_read_from_the_1x_global_block():
    values = """\
global:
  image:
    registry: quay.io
    repository: rhdh/rhdh-hub-rhel9
  catalogIndex:
    image:
      registry: quay.io
      repository: rhdh/plugin-catalog-index@sha256
      # tag is set to digest via prepare.sh script
      tag: "9cc07f47f2b975d1658991b9d0ca0f38f7690b36775292e1788e1a7da42bad47"
upstream:
  backstage:
    image:
      registry: quay.io
"""
    pinned = RC.parse_chart_catalog_index(values)

    assert (
        pinned["digest"]
        == "sha256:9cc07f47f2b975d1658991b9d0ca0f38f7690b36775292e1788e1a7da42bad47"
    )
    assert pinned["repository"] == "rhdh/plugin-catalog-index@sha256"


def test_chart_without_a_catalog_index_block_is_null():
    assert RC.parse_chart_catalog_index("image:\n  registry: quay.io\n") is None


@pytest.mark.parametrize(
    "job,short",
    [
        (
            "periodic-ci-redhat-developer-rhdh-release-2.1-e2e-ocp-helm-nightly",
            "e2e-ocp-helm-nightly",
        ),
        (
            "periodic-ci-redhat-developer-rhdh-plugin-export-overlays-release-2.1-e2e-ocp-helm-nightly",
            "e2e-ocp-helm-nightly",
        ),
        (
            "periodic-ci-redhat-developer-rhdh-main-e2e-eks-operator-nightly",
            "e2e-eks-operator-nightly",
        ),
    ],
)
def test_job_names_split_into_branch_and_test(job, short):
    assert RC.job_short_name(job) == short


def test_build_numbers_are_compared_within_a_stream():
    assert RC.compare_build("2.1-169", "2.1-169", "2.1") == "rc"
    assert RC.compare_build("2.1-170", "2.1-169", "2.1") == "newer"
    assert RC.compare_build("2.1-168", "2.1-169", "2.1") == "older"
    assert RC.compare_build("2.1", "2.1-169", "2.1") == "unknown"
    assert RC.compare_build("2.2-3", "2.1-169", "2.1") == "unknown"


def test_scan_table_marks_a_job_that_never_ran():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    table = RC.render_scan_table(
        {
            "since": "2026-12-16T00:00:00Z",
            "jobs": [
                {
                    "repo": RC.RHDH_REPO,
                    "repo_key": "rhdh",
                    "name": "e2e-ocp-v4-18-helm-nightly",
                    "runs": [],
                    "best_run": None,
                    "verdict": "not-run",
                    "running": None,
                }
            ],
            "version": announcement["version"],
        }
    )

    assert "⛔ not-run" in table
    assert "no run since 2026-12-16T00:00:00Z" in table


def test_plan_table_shows_trigger_inputs_only_for_gaps():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    ok_table = RC.render_plan_table(RC.plan(announcement, scan_fixture()))
    gap_table = RC.render_plan_table(RC.plan(announcement, scan_fixture(verdict="older")))

    assert "/rhdh-prow-trigger" not in ok_table
    assert "--chart-version 2.1-258-CI" in gap_table


# --- Tag history: a floating tag traced to the digest it pointed at ---

TAG_HISTORY = [
    {
        "name": "2.1",
        "digest": INDEX_DIGEST,
        "start_ts": 1797463274,  # 2026-12-16T23:21:14Z
        "end_ts": None,
    },
    {
        "name": "2.1",
        "digest": INDEX_CHILD,
        "start_ts": 1797461723,  # 2026-12-16T22:55:23Z
        "end_ts": 1797463274,
    },
]


def test_tag_history_resolves_the_interval_that_contains_the_line_time():
    result = RC.tag_history_digest(
        TAG_HISTORY,
        "2.1",
        RC._parse_time("2026-12-16T23:00:00Z"),
        True,
        window("2026-12-16T22:59:00Z", "2026-12-16T23:30:00Z"),
    )

    assert result["state"] == "resolved"
    assert result["digest"] == INDEX_CHILD


def test_tag_history_prefers_the_interval_at_the_precise_instant():
    result = RC.tag_history_digest(
        TAG_HISTORY,
        "2.1",
        RC._parse_time("2026-12-17T02:37:03Z"),
        True,
        window(),
    )

    assert result["state"] == "resolved"
    assert result["digest"] == INDEX_DIGEST


def test_tag_history_is_ambiguous_when_the_tag_moved_and_only_the_run_start_is_known():
    result = RC.tag_history_digest(
        TAG_HISTORY,
        "2.1",
        RC._parse_time("2026-12-16T22:55:23Z"),
        False,
        window("2026-12-16T22:55:23Z", "2026-12-16T23:30:00Z"),
    )

    assert result["state"] == "ambiguous"


def test_tag_history_without_a_matching_interval_is_missing():
    result = RC.tag_history_digest(
        TAG_HISTORY,
        "2.1",
        RC._parse_time("2026-12-16T21:00:00Z"),
        True,
        window(),
    )

    assert result["state"] == "missing"


def test_tag_history_for_an_unknown_tag_is_missing():
    assert (
        RC.tag_history_digest([], "2.1", RC._parse_time("2026-12-17T02:37:03Z"), True, window())[
            "state"
        ]
        == "missing"
    )


def test_floating_catalog_index_tag_becomes_rc_through_tag_history():
    components, verdict = classify(
        OPERATOR_LOG,
        resolver=tag_resolver({"rhdh/plugin-catalog-index": TAG_HISTORY}),
        run_window=window(),
    )

    assert components["catalog-index"]["state"] == "rc"
    resolved = [item for item in components["catalog-index"]["evidence"] if item.get("tag")]
    assert resolved and resolved[0]["resolved_from"] == "tag-history"
    assert resolved[0]["tag"] == "2.1"
    assert verdict == "partial"  # the operator component is still unproven


def test_floating_tag_without_history_stays_unknown():
    components, _ = classify(OPERATOR_LOG, resolver=tag_resolver({}), run_window=window())

    assert components["catalog-index"]["state"] == "unknown"


def test_evidence_names_a_tag_history_resolution():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    components = RC.classify_components(
        RC.parse_step_log(OPERATOR_LOG)["observations"],
        announcement,
        DIGEST_SETS,
        build_lookup({}),
        tag_resolver({"rhdh/plugin-catalog-index": TAG_HISTORY}),
        window(),
    )
    run = {"components": components, "operator_csv": None}

    assert "catalog-index=rc(2.1@tag-history)" in RC._evidence_text(run)


# --- Preflight against a stub registry ---

HELM_MEDIA_TYPE = "application/vnd.cncf.helm.chart.content.v1.tar+gzip"
CHART_DIGEST = "sha256:56938625b1be2ddc266876cdcd27b8d8c2302144a3a3d05d66b7144abbdfd2f7"
CHART_TAG_DIGEST = "sha256:7bf466471839a93b3e0fabed77e48fdd8943c202835e20dbbf784d65f683b6b6"


def chart_layer(values: str) -> bytes:
    """Build the gzipped chart layer a Helm OCI manifest points at."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        data = values.encode()
        info = tarfile.TarInfo("chart/values.yaml")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def helm_manifest(digest: str, layer_digest: str) -> dict:
    return {
        "status": 200,
        "digest": digest,
        "media_type": "application/vnd.oci.image.manifest.v1+json",
        "body": {
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "layers": [{"mediaType": HELM_MEDIA_TYPE, "digest": layer_digest, "size": 1}],
        },
    }


def index_manifest(digest: str, children: list[str]) -> dict:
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
    """A registry stand-in keyed by (repository, reference) and by blob digest."""

    def __init__(self, manifests=None, blobs=None):
        self.manifests = manifests or {}
        self.blobs = blobs or {}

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

    def blob(self, repository, digest):
        return self.blobs[digest]

    def tags(self, repository, like):  # noqa: ARG002 - signature is the contract
        return []

    def tag_history(self, repository, tag):  # noqa: ARG002 - signature is the contract
        return []


VALUES_PINNING_RC = f"""\
catalogIndex:
  image:
    registry: quay.io
    repository: rhdh/plugin-catalog-index
    tag: ''
    digest: {INDEX_DIGEST}
"""

VALUES_PINNING_OTHER = f"""\
catalogIndex:
  image:
    registry: quay.io
    repository: rhdh/plugin-catalog-index
    tag: ''
    digest: sha256:{"9" * 64}
"""


def preflight_fixture(chart_values: str, *, tag_manifest: dict | None = None) -> dict:
    """A registry that agrees with the announcement, with one chart of our choosing."""
    layer = "sha256:" + "a" * 64
    manifests = {
        ("rhdh/rhdh-hub-rhel10", "2.1-169"): index_manifest(HUB_DIGEST, [HUB_CHILD]),
        ("rhdh/rhdh-hub-rhel10", HUB_DIGEST): index_manifest(HUB_DIGEST, [HUB_CHILD]),
        ("rhdh/plugin-catalog-index", "2.1-134"): index_manifest(INDEX_DIGEST, [INDEX_CHILD]),
        ("rhdh/plugin-catalog-index", INDEX_DIGEST): index_manifest(INDEX_DIGEST, [INDEX_CHILD]),
        ("rhdh/rhdh-rhel10-operator", "2.1-166"): index_manifest(OPERATOR_DIGEST, []),
        ("rhdh/rhdh-rhel10-operator", OPERATOR_DIGEST): index_manifest(OPERATOR_DIGEST, []),
        ("rhdh/rhdh-operator-bundle", "2.1-205"): {
            "status": 200,
            "digest": BUNDLE_DIGEST,
            "media_type": "application/vnd.oci.image.manifest.v1+json",
            "body": {"layers": []},
        },
        ("rhdh/rhdh-operator-bundle", BUNDLE_DIGEST): {
            "status": 200,
            "digest": BUNDLE_DIGEST,
            "media_type": "application/vnd.oci.image.manifest.v1+json",
            "body": {"layers": []},
        },
        ("rhdh/rhdh-must-gather-rhel10", "2.1-75"): index_manifest(MUST_GATHER_DIGEST, []),
        ("rhdh/rhdh-must-gather-rhel10", MUST_GATHER_DIGEST): index_manifest(
            MUST_GATHER_DIGEST, []
        ),
        ("rhdh/chart", "2.1-258-CI"): tag_manifest or helm_manifest(CHART_DIGEST, layer),
    }
    return {"manifests": manifests, "blobs": {layer: chart_layer(chart_values)}}


def test_preflight_passes_when_everything_agrees_and_the_chart_pins_the_rc_index():
    fixture = preflight_fixture(VALUES_PINNING_RC)
    report = RC.preflight(RC.parse_announcement(ANNOUNCEMENT_211), FakeQuay(**fixture))

    assert report["ok"] is True, report["problems"]
    assert report["chart"]["state"] == "match"
    assert report["chart"]["pins_announced_index"] is True
    assert report["chart"]["catalog_index"]["digest"] == INDEX_DIGEST
    assert {entry["state"] for entry in report["components"].values()} == {"match"}


def test_preflight_fails_when_the_chart_pins_a_different_index():
    report = RC.preflight(
        RC.parse_announcement(ANNOUNCEMENT_211),
        FakeQuay(**preflight_fixture(VALUES_PINNING_OTHER)),
    )

    assert report["ok"] is False
    assert report["chart"]["pins_announced_index"] is False
    assert any("not the announced index" in problem for problem in report["problems"])


def test_preflight_reads_values_from_the_tag_when_the_chart_tag_moved():
    fixture = preflight_fixture(
        VALUES_PINNING_RC, tag_manifest=helm_manifest(CHART_TAG_DIGEST, "sha256:" + "a" * 64)
    )
    fixture["manifests"][("rhdh/chart", CHART_DIGEST)] = index_manifest(
        CHART_DIGEST, ["sha256:" + "b" * 64]
    )
    report = RC.preflight(RC.parse_announcement(ANNOUNCEMENT_211), FakeQuay(**fixture))

    assert report["chart"]["state"] == "tag-moved"
    assert report["chart"]["values_source"] == "tag"
    assert report["chart"]["pins_announced_index"] is True
    assert report["ok"] is True
    # No tag history proves the same build here, so the moved tag stays a problem.
    assert any("resolves to" in problem for problem in report["problems"])


def test_preflight_falls_back_to_the_announced_index_child_for_values():
    """The announced chart digest may be an index; the Helm layer can sit below it."""
    layer = "sha256:" + "c" * 64
    child = "sha256:" + "d" * 64
    fixture = preflight_fixture(VALUES_PINNING_RC)
    fixture["manifests"][("rhdh/chart", "2.1-258-CI")] = index_manifest("sha256:" + "e" * 64, [])
    fixture["manifests"][("rhdh/chart", CHART_DIGEST)] = index_manifest(CHART_DIGEST, [child])
    fixture["manifests"][("rhdh/chart", child)] = helm_manifest(child, layer)
    fixture["blobs"][layer] = chart_layer(VALUES_PINNING_RC)
    report = RC.preflight(RC.parse_announcement(ANNOUNCEMENT_211), FakeQuay(**fixture))

    assert report["chart"]["values_source"] == "announced-child"
    assert report["chart"]["pins_announced_index"] is True


def test_preflight_reports_a_missing_tag_as_missing():
    fixture = preflight_fixture(VALUES_PINNING_RC)
    del fixture["manifests"][("rhdh/plugin-catalog-index", "2.1-134")]
    fixture["manifests"][("rhdh/plugin-catalog-index", "2.1-134")] = {
        "status": 404,
        "digest": None,
        "media_type": None,
        "body": None,
    }
    report = RC.preflight(RC.parse_announcement(ANNOUNCEMENT_211), FakeQuay(**fixture))

    assert report["components"]["catalog-index"]["state"] == "missing"
    assert report["ok"] is False


def test_preflight_reports_a_moved_tag_whose_digest_is_gone_as_mismatch():
    fixture = preflight_fixture(VALUES_PINNING_RC)
    fixture["manifests"][("rhdh/rhdh-hub-rhel10", "2.1-169")] = index_manifest(
        "sha256:" + "f" * 64, []
    )
    del fixture["manifests"][("rhdh/rhdh-hub-rhel10", HUB_DIGEST)]
    report = RC.preflight(RC.parse_announcement(ANNOUNCEMENT_211), FakeQuay(**fixture))

    assert report["components"]["hub"]["state"] == "mismatch"
    assert report["ok"] is False


def test_preflight_does_not_pass_a_chart_it_could_not_check():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    announcement["chart"] = None
    report = RC.preflight(announcement, FakeQuay(**preflight_fixture(VALUES_PINNING_RC)))

    assert report["chart"]["state"] == "not-announced"
    assert report["ok"] is False
    assert any("no chart build" in problem for problem in report["problems"])


def test_helm_chart_values_reads_the_top_level_values_file():
    layer = "sha256:" + "a" * 64
    manifest = helm_manifest(CHART_DIGEST, layer)
    quay = FakeQuay(blobs={layer: chart_layer(VALUES_PINNING_RC)})

    text, digest = RC.helm_chart_values(quay, "rhdh/chart", manifest)

    assert "catalogIndex:" in text
    assert digest == layer


def test_helm_chart_values_ignores_a_manifest_without_a_chart_layer():
    quay = FakeQuay()

    assert RC.helm_chart_values(quay, "rhdh/chart", index_manifest(CHART_DIGEST, [])) is None


# --- Untrusted input must not abort the report ---


def test_unreadable_job_history_json_is_an_error_not_a_crash():
    with pytest.raises(RC.RcVerifyError):
        RC.json_array_after('allBuilds = [{"ID": 1},]', "allBuilds")


def test_job_history_without_the_array_is_empty():
    assert RC.json_array_after("nothing here", "allBuilds") == []


@pytest.mark.parametrize("value", ["", "yesterday", "2026-13-01T00:00:00Z"])
def test_unreadable_timestamps_are_errors(value):
    with pytest.raises(RC.RcVerifyError):
        RC._parse_time(value)


def test_optional_time_is_none_for_an_unreadable_value():
    assert RC._optional_time("not a time") is None
    assert RC._optional_time(None) is None


def test_http_response_bodies_are_capped_keeping_head_and_tail(monkeypatch):
    head = b"head-marker"
    tail = b"tail-marker"
    body = head + b"x" * (RC.MAX_RESPONSE_BYTES + 1024 * 1024) + tail

    class FakeResponse:
        status = 200
        headers = {"Content-Type": "text/plain"}

        def read(self, *_args):
            return body

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    monkeypatch.setattr(RC.OPENER, "open", lambda *_a, **_kw: FakeResponse())
    status, _, received = RC.http_get("https://example.test/log.txt")

    assert status == 200
    assert received.startswith(head)
    assert received.endswith(tail)
    assert len(received) < len(body)
    assert b"truncated" in received


# --- Sanity parsing edge cases ---


def test_release_sanity_without_digests_is_unknown_not_a_mismatch():
    comments = [
        {
            "created_at": "2026-12-17T13:58:40Z",
            "html_url": "https://github.com/new",
            "body": (
                "### Release plugin sanity: passed\n\n- Chart: `2.1-258-CI`\n"
                "- Image: `quay.io/rhdh/rhdh-hub-rhel10:2.1`\n"
                "- Catalog index: `quay.io/rhdh/plugin-catalog-index:2.1`\n"
            ),
        }
    ]
    result = RC.release_sanity_result(
        RC.parse_release_sanity_comments(comments), "2.1-258-CI", DIGEST_SETS
    )

    assert result["status"] == "unknown"


# --- Fail closed ---


class FakeProw:
    """A Prow stand-in: job lists, histories, prowjob specs, and step logs."""

    def __init__(self, jobs=None, history=None, logs=None):
        self.jobs = jobs or []
        self.history = history or {}
        self.logs = logs or {}

    def configured_jobs(self, repo):  # noqa: ARG002 - signature is the contract
        return list(self.jobs)

    def job_history(self, job):
        return self.history.get(job, [])

    def prowjob(self, job, run_id):  # noqa: ARG002 - signature is the contract
        return {}

    def step_log(self, job, run_id):  # noqa: ARG002 - signature is the contract
        return self.logs.get(job)


def test_scan_reports_a_branch_with_no_configured_jobs_as_a_problem():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    report = RC.scan(
        announcement,
        since=RC._parse_time("2026-12-16T00:00:00Z"),
        repo_keys=("rhdh",),
        max_runs=1,
        prow=FakeProw(jobs=[]),
        quay=FakeQuay(**preflight_fixture(VALUES_PINNING_RC)),
    )

    assert report["jobs"] == []
    assert any("no configured nightly job" in problem for problem in report["problems"])


def test_plan_with_an_empty_scan_fails_closed():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    report = RC.plan(announcement, {"configured": {}, "jobs": []})

    assert report["ok"] is False
    assert report["required"] == []
    assert report["problems"]


def test_scan_survives_a_run_whose_history_timestamp_is_unreadable():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    job = "periodic-ci-redhat-developer-rhdh-release-2.1-e2e-ocp-helm-nightly"
    prow = FakeProw(
        jobs=[job],
        history={job: [{"id": "1", "started": "not-a-time", "result": "SUCCESS", "url": "u"}]},
    )
    report = RC.scan(
        announcement,
        since=RC._parse_time("2026-12-16T00:00:00Z"),
        repo_keys=("rhdh",),
        max_runs=1,
        prow=prow,
        quay=FakeQuay(**preflight_fixture(VALUES_PINNING_RC)),
    )

    assert report["jobs"][0]["verdict"] == "unverified"
    assert report["jobs"][0]["error"]


def test_scan_classifies_a_run_end_to_end_with_a_stub_registry():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    job = "periodic-ci-redhat-developer-rhdh-release-2.1-e2e-ocp-helm-nightly"
    prow = FakeProw(
        jobs=[job],
        history={
            job: [
                {
                    "id": "1",
                    "started": "2026-12-17T02:37:00Z",
                    "duration": 3_600_000_000_000,
                    "result": "SUCCESS",
                    "url": "https://prow.example/1",
                }
            ]
        },
        logs={job: HELM_LOG},
    )
    report = RC.scan(
        announcement,
        since=RC._parse_time("2026-12-16T00:00:00Z"),
        repo_keys=("rhdh",),
        max_runs=2,
        prow=prow,
        quay=FakeQuay(**preflight_fixture(VALUES_PINNING_RC)),
    )

    run = report["jobs"][0]["best_run"]
    assert run["verdict"] == "partial"  # chart 2.1-256-CI is older than the RC
    assert run["components"]["hub"]["state"] == "rc"


def test_trigger_inputs_refuse_a_value_that_is_not_a_build():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    announcement["chart"]["version"] = "2.1-258-CI; rm -rf /"
    requirement = {
        "name": "e2e-ocp-helm-nightly",
        "members": ["e2e-ocp-helm-nightly"],
        "default": "e2e-ocp-helm-nightly",
        "repo": RC.RHDH_REPO,
        "repo_key": "rhdh",
        "group": False,
    }
    trigger = RC.trigger_inputs(announcement, requirement, "e2e-ocp-helm-nightly")

    assert "--chart-version" not in trigger["args"]
    assert trigger["warnings"]
    assert "rm -rf" not in trigger["command"]


def test_redirect_handler_drops_the_token_when_the_host_changes():
    handler = RC._SafeRedirectHandler()
    request = urllib.request.Request(
        "https://quay.io/v2/rhdh/chart/manifests/2.1-258-CI",
        headers={"Authorization": "Bearer secret"},
    )

    cross_host = handler.redirect_request(
        request, None, 302, "Found", {}, "https://cdn.example.test/blob"
    )
    same_host = handler.redirect_request(
        request, None, 302, "Found", {}, "https://quay.io/v2/rhdh/chart/blobs/x"
    )

    assert cross_host.get_header("Authorization") is None
    assert same_host.get_header("Authorization") == "Bearer secret"


# --- Headline, build lookup, run choice, and the scan window ---


def test_headline_stops_where_the_image_list_starts_on_the_same_line():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)

    assert "2.1.1 RC1 is available" in announcement["header"]
    assert "quay.io" not in announcement["header"]
    assert "```" not in announcement["header"]


def test_build_lookup_names_a_digest_whose_build_tag_was_re_pointed(monkeypatch):
    respun = "sha256:" + "7" * 64
    current = "sha256:" + "8" * 64
    urls = []

    def fake_get(url, **_kwargs):
        urls.append(url)
        tags = [
            {"name": "2.1-170", "manifest_digest": current, "start_ts": 20},
            {"name": "2.1-170", "manifest_digest": respun, "start_ts": 10, "end_ts": 20},
        ]
        return 200, {}, json.dumps({"tags": tags}).encode()

    monkeypatch.setattr(RC, "http_get", fake_get)
    lookup = RC.quay_build_lookup(RC.Quay())

    assert lookup("rhdh/rhdh-hub-rhel10", respun, "2.1") == 170
    assert "onlyActiveTags=false" in urls[0]


def scanned(run_id, started, verdict, states, result="SUCCESS"):
    return {
        "id": run_id,
        "started": started,
        "result": result,
        "verdict": verdict,
        "components": {name: {"state": state, "evidence": []} for name, state in states.items()},
    }


def test_best_run_prefers_the_run_that_proved_more_rc_components():
    older_chart = scanned(
        "1",
        "2026-12-17T02:30:00Z",
        "partial",
        {"hub": "rc", "catalog-index": "rc", "chart": "older"},
    )
    moved_on = scanned(
        "2",
        "2026-12-18T02:30:00Z",
        "partial",
        {"hub": "unknown", "catalog-index": "newer", "chart": "newer"},
    )

    assert RC.best_run([older_chart, moved_on])["id"] == "1"


def test_select_runs_keeps_the_newest_and_the_oldest_in_the_window():
    runs = [{"id": str(index)} for index in range(10, 0, -1)]

    picked = RC.select_runs(runs, 4)

    assert [run["id"] for run in picked] == ["10", "3", "2", "1"]
    assert RC.select_runs(runs[:3], 4) == runs[:3]


class HistoryQuay(FakeQuay):
    """A FakeQuay whose tag history is keyed by (repository, tag)."""

    def __init__(self, history=None, **kwargs):
        super().__init__(**kwargs)
        self.history = history or {}

    def tag_history(self, repository, tag):
        return self.history.get((repository, tag), [])


def test_scan_without_since_opens_the_window_before_the_first_push():
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    pushed = int(RC._parse_time("2026-12-15T17:33:00Z").timestamp())
    job = "periodic-ci-redhat-developer-rhdh-release-2.1-e2e-ocp-helm-nightly"

    def history_run(run_id, started):
        return {
            "id": run_id,
            "started": started,
            "duration": 1,
            "result": "SUCCESS",
            "url": f"https://prow.example/{run_id}",
        }

    prow = FakeProw(
        jobs=[job],
        history={
            job: [
                history_run("2", "2026-12-16T02:30:00Z"),
                history_run("1", "2026-12-15T02:30:00Z"),
            ]
        },
    )
    quay = HistoryQuay(
        history={
            ("rhdh/rhdh-hub-rhel10", "2.1-169"): [
                {"name": "2.1-169", "digest": HUB_DIGEST, "start_ts": pushed, "end_ts": None}
            ]
        },
        **preflight_fixture(VALUES_PINNING_RC),
    )

    report = RC.scan(
        announcement, since=None, repo_keys=("rhdh",), max_runs=4, prow=prow, quay=quay
    )

    assert report["since_source"] == "push-time"
    assert report["pushed"] == {"hub": "2026-12-15T17:33:00Z"}
    assert report["since"] == "2026-12-15T11:33:00Z"
    assert [run["id"] for run in report["jobs"][0]["runs"]] == ["2"]


def test_preflight_lists_images_it_cannot_resolve_as_not_checked():
    report = RC.preflight(
        RC.parse_announcement(ANNOUNCEMENT_211), FakeQuay(**preflight_fixture(VALUES_PINNING_RC))
    )

    refs = [entry["ref"] for entry in report["not_checked"]]
    assert "registry.redhat.io/rhel10/postgresql-18" in refs
    assert all("authentication" in entry["reason"] for entry in report["not_checked"])
