"""Offline behavior tests for RC announcement parsing and normalization.

The text fixtures under `fixtures/rc_announcements/` are the messages exactly as
they were posted in `#forum-rhdh-releases`: the bot's standard format, the
`repo:tag (@sha256:...)` drift in 1.9.10, a human-written 1.10.7 with `_italic_`
and `<url>` links, and the 2.1.0 chart-image/install.sh conflict. Nothing here
reaches the network: the module's HTTP and subprocess entry points are replaced
with failures, so a new call site cannot sneak in unnoticed.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = PROJECT_ROOT / "skills" / "release" / "rhdh-rc-verify" / "scripts" / "rc_verify.py"
SPEC = importlib.util.spec_from_file_location("rc_verify_parse", SCRIPT)
assert SPEC and SPEC.loader
RC = importlib.util.module_from_spec(SPEC)
sys.modules["rc_verify_parse"] = RC
SPEC.loader.exec_module(RC)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "rc_announcements"


def digest(char: str) -> str:
    """A syntactically valid digest that is easy to read in a failure."""
    return "sha256:" + char * 64


# Every real announcement, keyed by its fixture. Chart is
# (build, version, namespace, digest); install_build is present only when the
# message's chart image and install.sh disagree.
ANNOUNCEMENTS = {
    "1.9.10.txt": {
        "version": "1.9.10",
        "kind": "z-stream",
        "rc": None,
        "components": {
            "hub": (
                "1.9-259",
                "sha256:67d204402d3dc5a830120d97b67100fe5edab5d53b4064f44c2fde470d94262a",
            ),
            "operator-bundle": (
                "1.9-287",
                "sha256:491fd54d5f21c35beb1479a016d5c723795050a080c51237c2036454268bae23",
            ),
            "operator": (
                "1.9-145",
                "sha256:d9a3a2da1ef8fd7d6c2b3ea7c93e1de1d8d1d297b9621de1121153fd98e2eb6c",
            ),
        },
        "chart": ("1.9-259", "1.9-259-CI", "rhdh-1-9-10-rc", None),
    },
    "1.10.6.txt": {
        "version": "1.10.6",
        "kind": "z-stream",
        "rc": None,
        "components": {
            "must-gather": (
                "1.10-16",
                "sha256:acdaee4bad366af4cec77dce41187d98ffa5b4dc3473d7c6af57821556c38157",
            ),
            "hub": (
                "1.10-209",
                "sha256:81ec160675e4d435b55e50b453d02505263194d4be64255956e52b0acef4847d",
            ),
            "operator-bundle": (
                "1.10-121",
                "sha256:ba81baa22c5c75c71e361e15ec6b24194981edfd6cc5a3958c28eb6c7581b614",
            ),
            "rag-content": (
                "1.10-19",
                "sha256:7ad184f49ecb1b2e9e012cfbd3874fad31ad59b706f6184338c85233d019fdb2",
            ),
            "operator": (
                "1.10-116",
                "sha256:368acabec99e4865bbc24453deb4617125cb21ac0bac8bbd532c7288d176adb9",
            ),
            "catalog-index": (
                "1.10-118",
                "sha256:a607265fbaee840b6519f6441df278e669c2fd330edf60abbeb743263a8485e3",
            ),
        },
        "chart": ("1.10-209", "1.10-209-CI", "rhdh-1-10-6-rc", None),
    },
    "1.10.7.txt": {
        "version": "1.10.7",
        "kind": "z-stream",
        "rc": None,
        "components": {
            "must-gather": (
                "1.10-19",
                "sha256:13bb1d6abb54d9302ef7651fa24ea3fa9e20b7e1830b8887b5c28d1bbe233428",
            ),
            "rag-content": (
                "1.10-24",
                "sha256:b133190b44a52f861ccce20165f20d31f02a5ac4e03a6b7c4f665f5571f82b06",
            ),
            "hub": (
                "1.10-218",
                "sha256:d83fcbf763438a5de3e17d911679969b4e5adffa8d162cb99e87747776935dbd",
            ),
            "operator-bundle": (
                "1.10-139",
                "sha256:678190bb06b817aa80ccfb9a1d1c92564e9d1044cdb1650b299ae719d16bcdee",
            ),
            "operator": (
                "1.10-126",
                "sha256:2d827688afc28f7d7a4c077c6bcc6c8f7b31650cc9e19ce3e92bd6158fcde041",
            ),
            "catalog-index": (
                "1.10-134",
                "sha256:0949e82af9535b29ddf0a747d07be948adcbd410123fd07fe291b2c6a210ae5f",
            ),
        },
        # The human-written message lists no chart image, only install.sh.
        "chart": ("1.10-218", "1.10-218-CI", "rhdh-1-10-7-rc", None),
    },
    "1.10.8.txt": {
        "version": "1.10.8",
        "kind": "z-stream",
        "rc": None,
        "components": {
            "must-gather": (
                "1.10-30",
                "sha256:b91aa4b32bcfe689724c98ffea3da1fb48a42f009f153b75b5427da13e5b6801",
            ),
            "rag-content": (
                "1.10-29",
                "sha256:d8c18afd9dc66910efd3700ec30e25ac1b6493bad52b7a40a635e8139868264e",
            ),
            "hub": (
                "1.10-235",
                "sha256:73a7f7d38ce52861d66cd71ef82b8af49388bbec91a2d923c29d76443df71010",
            ),
            "operator-bundle": (
                "1.10-159",
                "sha256:b62386092396d70a696592e1dbddf5a1d1e1736bcde073b859a5a9089266f4b9",
            ),
            "operator": (
                "1.10-133",
                "sha256:12aa21fc7272848487eb362a4e258f466c180a12e63bed2042f8972ea7a506a7",
            ),
            "catalog-index": (
                "1.10-143",
                "sha256:1c78f74a9d27e0edf283488e496cd0495592abda913a50cb6fcc8bd9a7b2f321",
            ),
        },
        "chart": ("1.10-235", "1.10-235-CI", "rhdh-1-10-8-rc", None),
    },
    "1.10.9.txt": {
        "version": "1.10.9",
        "kind": "z-stream",
        "rc": None,
        "components": {
            "must-gather": (
                "1.10-45",
                "sha256:7284f94201cde9637254b1688416ae81696cd3bd92e420763dc98a389558f0e5",
            ),
            "rag-content": (
                "1.10-33",
                "sha256:fbc5ca1b7e85f000cda084f5f8b7363455db62ff8ced8031a289abb5ffbc9a68",
            ),
            "hub": (
                "1.10-253",
                "sha256:d6c3c21df46c2cf0f2e7df7577fd469b0350aa5cfd80e4ca2a4c68aa20de44c7",
            ),
            "operator-bundle": (
                "1.10-185",
                "sha256:5a177a69e0d28282316f6be0d1c9d722a22ade7e3c7f1b0d7337caa16d8a2f51",
            ),
            "operator": (
                "1.10-146",
                "sha256:49e494b46cec00e8ce4e3ab38aeeae74c181df89ebb5d8eea4125dbd69d2f042",
            ),
            "catalog-index": (
                "1.10-152",
                "sha256:9cc07f47f2b975d1658991b9d0ca0f38f7690b36775292e1788e1a7da42bad47",
            ),
        },
        "chart": ("1.10-253", "1.10-253-CI", "rhdh-1-10-9-rc", None),
    },
    "2.1.0-rc.txt": {
        "version": "2.1.0",
        "kind": "y-stream",
        "rc": None,
        "components": {
            "must-gather": (
                "2.1-43",
                "sha256:0415957557e713e202c0761fd1b4adecafe972ef8bbb783ffda350470761567d",
            ),
            "hub": (
                "2.1-131",
                "sha256:5a19d76434a807d6f5ac582fcea2fa48e573daf92018a6f37e6fc2f0cfbf970f",
            ),
            "operator-bundle": (
                "2.1-79",
                "sha256:57571806579e7a877e5b56404f5d2c2db9774c0692752c4ed0ec03f7fe2e529e",
            ),
            "operator": (
                "2.1-124",
                "sha256:a303c5c4813ee0684fc36b40dfd6db3d64dd8d795a3bf8ada8a529a0757ca458",
            ),
            "catalog-index": (
                "2.1-122",
                "sha256:0e059aa661032f31bc36840b9a177bab13da33c4bc4683fe33bc05d4d05248ca",
            ),
        },
        "chart": (
            "2.1-196",
            "2.1-196-CI",
            "rhdh-2-1-0-rc",
            "sha256:c898a4a84e11548c45d0e518f63a2b7e46d9e447bee7b0a5696ac043d59cc4eb",
        ),
        "install_build": "2.1-131-CI",
    },
    "2.1.0-rc3.txt": {
        "version": "2.1.0",
        "kind": "y-stream",
        "rc": 3,
        "components": {
            "must-gather": (
                "2.1-43",
                "sha256:0415957557e713e202c0761fd1b4adecafe972ef8bbb783ffda350470761567d",
            ),
            "hub": (
                "2.1-132",
                "sha256:a356f97eddad3c854daf57a33d76230fff323d2a4266e8d5ddc82657bd942965",
            ),
            "operator-bundle": (
                "2.1-86",
                "sha256:384081631001888babf358aa292bbd0c2d157ef97591a96718e53302a20d724e",
            ),
            "operator": (
                "2.1-124",
                "sha256:a303c5c4813ee0684fc36b40dfd6db3d64dd8d795a3bf8ada8a529a0757ca458",
            ),
            "catalog-index": (
                "2.1-122",
                "sha256:0e059aa661032f31bc36840b9a177bab13da33c4bc4683fe33bc05d4d05248ca",
            ),
        },
        "chart": (
            "2.1-198",
            "2.1-198-CI",
            "rhdh-2-1-0-rc3",
            "sha256:5984e143f8d5fe4ef7dbed81a53e1c78493f67dce0cad5377324d87429f2c87f",
        ),
    },
    "2.1.0-rc4.txt": {
        "version": "2.1.0",
        "kind": "y-stream",
        "rc": 4,
        "components": {
            "must-gather": (
                "2.1-44",
                "sha256:46122c2fef691f48a747ef8f9863b039535b8b88c0ed8cb770e6476e7c6d7acf",
            ),
            "hub": (
                "2.1-133",
                "sha256:def251bcdedfe8108c9e3c7372e842b58c2ec163fcbdfad810b461198aa5b1d7",
            ),
            "operator-bundle": (
                "2.1-90",
                "sha256:9ba9c443e12012b5311bf8b54e12ae2c22ca61d8830586d141cee39cdcfce5fa",
            ),
            "operator": (
                "2.1-125",
                "sha256:0f4e8b46ff65bb81260e729ff5ef62ce6ce64a308f964d4e7affc160d4c7bdb2",
            ),
            "catalog-index": (
                "2.1-122",
                "sha256:0e059aa661032f31bc36840b9a177bab13da33c4bc4683fe33bc05d4d05248ca",
            ),
        },
        "chart": (
            "2.1-199",
            "2.1-199-CI",
            "rhdh-2-1-0-rc4",
            "sha256:55dff0e988468e746169fd9f3c04eafda3c221dcc27110901dc0976539570b2b",
        ),
    },
    "2.1.1-rc1.txt": {
        "version": "2.1.1",
        "kind": "z-stream",
        "rc": 1,
        "components": {
            "must-gather": (
                "2.1-75",
                "sha256:88acc7278f4c5c3bbafab25b5f4190ed56335c6c4cdd2c6fac2dadc554820e6c",
            ),
            "hub": (
                "2.1-169",
                "sha256:65985a0773ecfeb4d93aeb854278ce8198e0da15ad5c5f8a74629907b82dacbf",
            ),
            "operator-bundle": (
                "2.1-205",
                "sha256:e8072148a3e35614a49be828bba2791144458a0e7e32f13136b56d040385bc7e",
            ),
            "operator": (
                "2.1-166",
                "sha256:4d16cb3312fa481348f4873c7ad475e1e0b5ea9bc1a466c2a6aabf8001f077eb",
            ),
            "catalog-index": (
                "2.1-134",
                "sha256:b343353bda82e7cb8e523e1b1e82711f7c7608866f96a62a1640f370af44f36a",
            ),
        },
        "chart": (
            "2.1-258",
            "2.1-258-CI",
            "rhdh-2-1-1-rc1",
            "sha256:56938625b1be2ddc266876cdcd27b8d8c2302144a3a3d05d66b7144abbdfd2f7",
        ),
    },
}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """No test may reach the network or run a native CLI."""

    def unexpected_io(*_args, **_kwargs):
        pytest.fail("Unexpected network or subprocess access")

    monkeypatch.setattr(RC.OPENER, "open", unexpected_io)
    monkeypatch.setattr(RC.subprocess, "run", unexpected_io)


@pytest.mark.parametrize("name,expected", ANNOUNCEMENTS.items())
def test_real_announcement_parses_every_component_and_chart(name, expected):
    parsed = RC.parse_announcement((FIXTURES / name).read_text(encoding="utf-8"))

    assert parsed["source"] == "text"
    assert parsed["version"] == expected["version"]
    assert parsed["stream"] == ".".join(expected["version"].split(".")[:2])
    assert parsed["kind"] == expected["kind"]
    assert parsed["rc"] == expected["rc"]
    assert parsed["branch"] == f"release-{parsed['stream']}"
    assert {
        component: (image["tag"], image["digest"])
        for component, image in parsed["components"].items()
    } == expected["components"]
    assert (
        parsed["chart"]["build"],
        parsed["chart"]["version"],
        parsed["chart"]["namespace"],
        parsed["chart"]["digest"],
    ) == expected["chart"]
    assert parsed["chart"].get("install_build") == expected.get("install_build")
    assert parsed["complete"] is True
    assert parsed["missing"] == []
    assert bool(parsed["warnings"]) is ("install_build" in expected)


def test_tag_and_digest_in_the_same_reference():
    parsed = RC.parse_announcement(
        f"RHDH 2.2.0 RC3 is available\nquay.io/rhdh/rhdh-hub-rhel10:2.2-10@{digest('a')}\n"
    )

    assert parsed["rc"] == 3
    assert parsed["components"]["hub"]["tag"] == "2.2-10"
    assert parsed["components"]["hub"]["digest"] == digest("a")


def test_tag_follows_a_digest_reference():
    parsed = RC.parse_announcement(
        f"RHDH 2.2.0 RC3 is available\nquay.io/rhdh/rhdh-hub-rhel10@{digest('a')} 2.2-10\n"
    )

    assert parsed["components"]["hub"]["tag"] == "2.2-10"
    assert parsed["components"]["hub"]["digest"] == digest("a")


def test_digest_on_the_following_line_belongs_to_the_image():
    parsed = RC.parse_announcement(
        f"RHDH 2.2.0 RC3 is available\nquay.io/rhdh/rhdh-hub-rhel10 (2.2-10)\n{digest('a')}\n"
    )

    assert parsed["components"]["hub"]["tag"] == "2.2-10"
    assert parsed["components"]["hub"]["digest"] == digest("a")


def test_markdown_table_and_release_candidate_header():
    text = (
        "Release candidate 3 for RHDH 2.2.0 is out\n"
        "| Image | Build | Digest |\n"
        "|---|---|---|\n"
        f"| quay.io/rhdh/rhdh-hub-rhel10 | 2.2-10 | {digest('a')} |\n"
        f"| quay.io/rhdh/plugin-catalog-index | 2.2-5 | {digest('b')} |\n"
        "./install.sh 2.2-30-CI --namespace rhdh-2-2-0-rc3\n"
    )

    parsed = RC.parse_announcement(text)

    assert parsed["version"] == "2.2.0"
    assert parsed["rc"] == 3
    assert parsed["components"]["hub"]["tag"] == "2.2-10"
    assert parsed["components"]["hub"]["digest"] == digest("a")
    assert parsed["components"]["catalog-index"]["tag"] == "2.2-5"
    assert parsed["components"]["catalog-index"]["digest"] == digest("b")
    assert parsed["chart"]["version"] == "2.2-30-CI"
    assert parsed["complete"] is True


def test_lowercase_header_is_read():
    parsed = RC.parse_announcement(
        f"rc 4 for rhdh 2.2.0 is available\nquay.io/rhdh/rhdh-hub-rhel10:2.2-10@{digest('a')}\n"
    )

    assert parsed["version"] == "2.2.0"
    assert parsed["rc"] == 4


def test_rc_ordinal_without_the_word_available_is_a_header():
    parsed = RC.parse_announcement(
        f"RC3 2.2.0\nquay.io/rhdh/rhdh-hub-rhel10:2.2-10@{digest('a')}\n"
    )

    assert parsed["version"] == "2.2.0"
    assert parsed["rc"] == 3


def test_a_partial_message_names_every_missing_part():
    parsed = RC.parse_announcement(
        "RHDH 2.2.0 RC1 is available\nquay.io/rhdh/rhdh-hub-rhel10:2.2-10\n"
    )

    assert parsed["complete"] is False
    assert parsed["missing"] == [
        "hub: the announcement carries no digest",
        "catalog-index: the announcement lists no image",
        "chart: the announcement carries no chart build",
    ]


def test_a_message_without_images_is_incomplete_not_an_empty_success():
    parsed = RC.parse_announcement("RHDH 2.2.0 RC1 is available\n")

    assert parsed["components"] == {}
    assert parsed["complete"] is False
    assert len(parsed["missing"]) == 3


def test_the_chart_image_wins_over_a_conflicting_install_sh():
    text = (
        "RHDH 2.2.0 RC1 is available\n"
        f"quay.io/rhdh/rhdh-hub-rhel10@{digest('a')} (2.2-10)\n"
        f"quay.io/rhdh/plugin-catalog-index@{digest('b')} (2.2-5)\n"
        f"quay.io/rhdh/chart@{digest('c')} (2.2-30)\n"
        "./install.sh 2.2-31-CI --namespace rhdh-2-2-0-rc1\n"
    )

    parsed = RC.parse_announcement(text)

    assert parsed["chart"]["build"] == "2.2-30"
    assert parsed["chart"]["version"] == "2.2-30-CI"
    assert parsed["chart"]["install_build"] == "2.2-31-CI"
    assert parsed["warnings"] == [
        "chart: the chart image is build 2.2-30 but install.sh uses 2.2-31-CI; "
        "keeping the chart image build"
    ]


def test_parse_cli_writes_json_and_exits_zero(capsys):
    code = RC.main(["parse", "--file", str(FIXTURES / "2.1.1-rc1.txt")])
    captured = capsys.readouterr()

    assert code == 0
    assert json.loads(captured.out)["complete"] is True
    assert captured.err == ""


def test_parse_cli_prints_json_then_exits_three_when_incomplete(tmp_path, capsys):
    source = tmp_path / "rc.txt"
    source.write_text(
        "RHDH 2.2.0 RC1 is available\nquay.io/rhdh/rhdh-hub-rhel10:2.2-10\n",
        encoding="utf-8",
    )

    code = RC.main(["parse", "--file", str(source)])
    captured = capsys.readouterr()

    assert code == 3
    assert json.loads(captured.out)["complete"] is False
    assert "hub: the announcement carries no digest" in captured.err
    assert "chart: the announcement carries no chart build" in captured.err
    assert "--normalized" in captured.err


def normalized_payload() -> dict:
    return {
        "version": "2.2.0",
        "rc": 3,
        "components": {
            "hub": {
                "ref": "quay.io/rhdh/rhdh-hub-rhel10",
                "tag": "2.2-10",
                "digest": digest("a"),
            },
            "catalog-index": {
                "repository": "rhdh/plugin-catalog-index",
                "tag": "2.2-5",
                "digest": digest("b"),
            },
        },
        "chart": {
            "build": "2.2-30-CI",
            "digest": digest("c"),
            "namespace": "rhdh-2-2-0-rc3",
        },
    }


def test_normalized_derives_the_same_fields_as_a_text_parse():
    parsed = RC.parse_normalized(normalized_payload())

    assert parsed["source"] == "normalized"
    assert parsed["version"] == "2.2.0"
    assert parsed["stream"] == "2.2"
    assert parsed["kind"] == "y-stream"
    assert parsed["rc"] == 3
    assert parsed["branch"] == "release-2.2"
    assert parsed["components"]["hub"]["registry"] == "quay.io"
    assert parsed["components"]["hub"]["repository"] == "rhdh/rhdh-hub-rhel10"
    assert parsed["components"]["catalog-index"]["repository"] == "rhdh/plugin-catalog-index"
    assert parsed["chart"]["build"] == "2.2-30"
    assert parsed["chart"]["version"] == "2.2-30-CI"
    assert parsed["chart"]["namespace"] == "rhdh-2-2-0-rc3"
    assert parsed["complete"] is True
    assert parsed["missing"] == []
    assert parsed["warnings"] == []


def test_normalized_without_a_chart_is_incomplete():
    payload = normalized_payload()
    del payload["chart"]

    parsed = RC.parse_normalized(payload)

    assert parsed["complete"] is False
    assert parsed["missing"] == ["chart: the announcement carries no chart build"]


def test_normalized_1_9_needs_no_catalog_index():
    parsed = RC.parse_normalized(
        {
            "version": "1.9.10",
            "rc": None,
            "components": {
                "hub": {
                    "ref": "quay.io/rhdh/rhdh-hub-rhel9",
                    "tag": "1.9-259",
                    "digest": digest("a"),
                }
            },
            "chart": {"build": "1.9-259"},
        }
    )

    assert parsed["complete"] is True
    assert parsed["kind"] == "z-stream"


def test_parse_cli_accepts_a_normalized_file(tmp_path, capsys):
    source = tmp_path / "normalized.json"
    source.write_text(json.dumps(normalized_payload()), encoding="utf-8")

    code = RC.main(["parse", "--normalized", str(source)])
    captured = capsys.readouterr()

    assert code == 0
    payload = json.loads(captured.out)
    assert payload["source"] == "normalized"
    assert payload["complete"] is True
    assert payload["chart"]["version"] == "2.2-30-CI"
    assert captured.err == ""


def test_parse_normalized_reads_stdin(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(normalized_payload())))

    code = RC.main(["parse", "--normalized", "-"])
    captured = capsys.readouterr()

    assert code == 0
    assert json.loads(captured.out)["source"] == "normalized"


def test_normalized_reports_every_problem_at_once(tmp_path, capsys):
    source = tmp_path / "normalized.json"
    source.write_text(
        json.dumps(
            {
                "version": "2.2",
                "rc": "one",
                "components": {
                    "hub": {
                        "ref": "quay.io/rhdh/rhdh-hub-rhel10",
                        "tag": "latest",
                        "digest": "sha256:abc",
                    },
                    "operator": {
                        "ref": "registry.redhat.io/rhdh/rhdh-rhel10-operator",
                        "tag": "2.2-10",
                        "digest": digest("a"),
                    },
                    "nope": {"repository": "rhdh/plugin-catalog-index"},
                },
                "chart": {"build": "2.2-x"},
            }
        ),
        encoding="utf-8",
    )

    code = RC.main(["parse", "--normalized", str(source)])
    captured = capsys.readouterr()

    assert code == 2
    assert captured.out == ""
    for fragment in (
        "version: expected X.Y.Z",
        "rc: expected an integer or null",
        "components.nope: unknown component",
        "components.hub.tag: expected a build tag",
        "components.hub.digest: expected sha256",
        "components.operator: ref 'registry.redhat.io/rhdh/rhdh-rhel10-operator' is not under",
        "chart.build: expected a chart build",
    ):
        assert fragment in captured.err


def test_normalized_rejects_a_non_build_tag_embedded_in_the_ref():
    payload = normalized_payload()
    payload["components"]["hub"] = {
        "ref": "quay.io/rhdh/rhdh-hub-rhel10:latest",
        "digest": digest("a"),
    }

    with pytest.raises(RC.RcVerifyError) as error:
        RC.parse_normalized(payload)

    assert "components.hub.tag: expected a build tag" in str(error.value)


@pytest.mark.parametrize("command", ["preflight", "scan", "plan", "sanity"])
def test_downstream_commands_refuse_an_incomplete_announcement(command, tmp_path, capsys):
    announcement = tmp_path / "rc.json"
    announcement.write_text(
        json.dumps(
            {
                "version": "2.2.0",
                "complete": False,
                "missing": ["hub: the announcement carries no digest"],
            }
        ),
        encoding="utf-8",
    )
    argv = [command, "--announcement", str(announcement)]
    if command == "plan":
        argv += ["--scan", str(tmp_path / "missing-scan.json")]

    code = RC.main(argv)
    captured = capsys.readouterr()

    assert code == 2
    assert captured.out == ""
    assert "incomplete" in captured.err.lower()
    assert "hub: the announcement carries no digest" in captured.err
    assert "--normalized" in captured.err
