"""Offline behavior tests for the RC verification script.

Every fixture here was copied from a real announcement, Prow step log, or
GitHub comment. Nothing in this file reaches the network: the module's HTTP and
subprocess entry points are replaced with failures, so a new call site cannot
sneak in unnoticed.
"""

from __future__ import annotations

import importlib.util
import sys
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

    monkeypatch.setattr(RC.urllib.request, "urlopen", unexpected_io)
    monkeypatch.setattr(RC.subprocess, "run", unexpected_io)


def build_lookup(mapping: dict):
    """A digest -> build number lookup that answers only from the given mapping."""

    def lookup(repository, digest, stream):  # noqa: ARG001 - signature is the contract
        return mapping.get(digest)

    return lookup


def classify(log: str, result: str = "SUCCESS", repo_key: str = "rhdh", job="e2e-ocp-helm-nightly"):
    parsed = RC.parse_step_log(log)
    announcement = RC.parse_announcement(ANNOUNCEMENT_211)
    components = RC.classify_components(
        parsed["observations"], announcement, DIGEST_SETS, build_lookup({})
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
        "--catalog-index-image quay.io/rhdh/plugin-catalog-index:2.1-134"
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
        "quay.io/rhdh/plugin-catalog-index:2.1-134",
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
