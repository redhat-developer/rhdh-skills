"""Tests for rhdh-smoke-tests channel_graph.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = PROJECT_ROOT / "skills" / "release" / "rhdh-smoke-tests" / "scripts" / "channel_graph.py"
SPEC = importlib.util.spec_from_file_location("channel_graph", SCRIPT)
assert SPEC and SPEC.loader
GRAPH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GRAPH)

V1108 = "rhdh-operator.v1.10.8"
V1109 = "rhdh-operator.v1.10.9"
V210 = "rhdh-operator.v2.1.0"
V211 = "rhdh-operator.v2.1.1"
V212 = "rhdh-operator.v2.1.2"


def _entry(
    csv: str,
    *,
    replaces: str | None = None,
    skip_range: str | None = None,
    skips: list[str] | None = None,
) -> dict:
    raw: dict = {"name": csv}
    if replaces is not None:
        raw["replaces"] = replaces
    if skip_range is not None:
        raw["skipRange"] = skip_range
    if skips is not None:
        raw["skips"] = skips
    return raw


def _channel(name: str, entries: list[dict], package: str = "rhdh") -> dict:
    return {"schema": "olm.channel", "name": name, "package": package, "entries": entries}


def _fbc(*objects: dict) -> str:
    return "\n\n  ".join(json.dumps(obj) for obj in objects) + "\n"


def _write_fbc(tmp_path: Path, *objects: dict) -> Path:
    path = tmp_path / "iib.json"
    path.write_text(_fbc(*objects), encoding="utf-8")
    return path


def _pyxis_row(
    channel: str,
    csv: str,
    version: str,
    *,
    skip_range: str | None = None,
    replaces: str | None = None,
    latest: bool = False,
) -> dict:
    return {
        "channel_name": channel,
        "csv_name": csv,
        "version": version,
        "skip_range": skip_range,
        "replaces": replaces,
        "latest_in_channel": latest,
        "ocp_version": "4.21",
    }


def _run_path(
    tmp_path: Path,
    capsys,
    entries: list[dict],
    from_csv: str,
    to_csv: str,
    *,
    channel: str = "fast-2.1",
) -> tuple[int, dict | None, str]:
    fbc = _write_fbc(tmp_path, _channel(channel, entries))
    code = GRAPH.main(
        [
            "path",
            "--fbc",
            str(fbc),
            "--channel",
            channel,
            "--from",
            from_csv,
            "--to",
            to_csv,
            "--json",
        ]
    )
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if code == 0 and captured.out.strip() else None
    return code, payload, captured.err


def test_script_exists() -> None:
    assert SCRIPT.is_file()


def test_parse_fbc_stream_of_concatenated_objects_ignores_non_channels() -> None:
    text = _fbc(
        {"schema": "olm.package", "name": "rhdh", "defaultChannel": "fast-2.1"},
        _channel("fast-2.1", [_entry(V210), _entry(V211)]),
        {"schema": "olm.bundle", "name": V211, "package": "rhdh"},
        _channel("fast-1.10", [_entry(V1109)]),
        _channel("other", [_entry("other.v1.0.0")], package="other"),
    )

    channels = GRAPH.parse_fbc(text, "rhdh")

    assert [channel["name"] for channel in channels] == ["fast-2.1", "fast-1.10"]
    assert [entry["csv"] for entry in channels[0]["entries"]] == [V210, V211]


def test_parse_fbc_rejects_broken_json() -> None:
    with pytest.raises(GRAPH.ChannelGraphError):
        GRAPH.parse_fbc('{"schema": "olm.channel"} trailing', "rhdh")


def test_load_pyxis_paginates_until_a_short_page() -> None:
    pages = [
        {
            "data": [
                _pyxis_row("fast", V1108, "1.10.8", skip_range="<1.10.8"),
                _pyxis_row("fast-1.10", V1108, "1.10.8", skip_range="<1.10.8"),
            ],
            "total": 3,
        },
        {
            "data": [
                _pyxis_row("fast", V1109, "1.10.9", skip_range="<1.10.9", latest=True),
            ],
            "total": 3,
        },
    ]
    urls: list[str] = []

    def fake_fetch(url: str) -> dict:
        urls.append(url)
        return pages[len(urls) - 1]

    channels = GRAPH.load_pyxis("rhdh", "4.21", fetch=fake_fetch, page_size=2)

    assert len(urls) == 2
    assert "page=0" in urls[0]
    assert "page=1" in urls[1]
    assert "page_size=2" in urls[0]
    fast = GRAPH.find_channel(channels, "fast")
    assert fast is not None
    assert [entry["csv"] for entry in fast["entries"]] == [V1108, V1109]
    assert fast["head"]["csv"] == V1109


def test_load_pyxis_rejects_a_payload_without_data() -> None:
    with pytest.raises(GRAPH.ChannelGraphError):
        GRAPH.load_pyxis("rhdh", "4.21", fetch=lambda _url: {"total": 0})


def test_channel_head_prefers_latest_in_channel_over_a_higher_version() -> None:
    entries = [
        GRAPH.make_entry(V1108, (1, 10, 8, 1), "<1.10.8", "", latest=True),
        GRAPH.make_entry(V1109, (1, 10, 9, 1), "<1.10.9", ""),
    ]

    assert GRAPH.channel_head(entries)["csv"] == V1108


def test_channel_head_falls_back_to_the_highest_version() -> None:
    entries = [
        GRAPH.make_entry(V210, (2, 1, 0, 1), ">=1.10.0 <2.1.0", ""),
        GRAPH.make_entry(V211, (2, 1, 1, 1), ">=2.1.0 <2.1.1", ""),
    ]

    assert GRAPH.channel_head(entries)["csv"] == V211


def test_channels_json_reports_heads_and_missing_channels(monkeypatch, capsys) -> None:
    rows = [
        _pyxis_row("fast", V1108, "1.10.8", skip_range="<1.10.8", latest=True),
        _pyxis_row("fast", V1109, "1.10.9", skip_range="<1.10.9"),
        _pyxis_row("fast-1.10", V1109, "1.10.9", skip_range="<1.10.9"),
    ]
    monkeypatch.setattr(GRAPH, "fetch_json", lambda _url: {"data": rows, "total": len(rows)})

    code = GRAPH.main(
        [
            "channels",
            "--ocp",
            "4.21",
            "--channel",
            "fast",
            "--channel",
            "fast-1.10",
            "--channel",
            "missing",
            "--json",
        ]
    )

    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    heads = {channel["channel"]: channel["head"] for channel in payload["channels"]}
    assert heads == {"fast": V1108, "fast-1.10": V1109}
    assert payload["missing"] == ["missing"]


def test_a_source_is_required_because_entries_differ_per_ocp_minor() -> None:
    with pytest.raises(SystemExit) as exit_info:
        GRAPH.main(["channels", "--channel", "fast"])

    assert exit_info.value.code == 2


def test_channels_human_reports_missing_channel_and_exits_one(tmp_path, capsys) -> None:
    fbc = _write_fbc(tmp_path, _channel("fast", [_entry(V1109)]))

    code = GRAPH.main(["channels", "--fbc", str(fbc), "--channel", "fast", "--channel", "nope"])

    captured = capsys.readouterr()
    assert code == 1
    assert "fast: head rhdh-operator.v1.10.9" in captured.out
    assert "nope" in captured.err


def test_channels_exit_zero_when_every_channel_exists(tmp_path, capsys) -> None:
    fbc = _write_fbc(
        tmp_path,
        _channel("fast", [_entry(V1109)]),
        _channel("fast-2.1", [_entry(V210)]),
    )

    code = GRAPH.main(
        [
            "channels",
            "--fbc",
            str(fbc),
            "--channel",
            "fast",
            "--channel",
            "fast-2.1",
        ]
    )

    assert code == 0
    assert "fast-2.1: head rhdh-operator.v2.1.0" in capsys.readouterr().out


def test_path_one_hop_via_skip_range(tmp_path, capsys) -> None:
    entries = [
        _entry(V1108, replaces="rhdh-operator.v1.10.7", skip_range=">=1.10.0 <1.10.8"),
        _entry(V1109, replaces=V1108, skip_range=">=1.10.0 <1.10.9"),
    ]

    code, payload, _err = _run_path(tmp_path, capsys, entries, V1108, V1109)

    assert code == 0
    assert payload == {
        "channel": "fast-2.1",
        "from": V1108,
        "to": V1109,
        "hops": [V1109],
        "ok": True,
    }


def test_path_two_hops_when_the_head_skip_range_starts_at_the_previous_minor(
    tmp_path, capsys
) -> None:
    entries = [
        _entry(V210, replaces="rhdh-operator.v1.10.6", skip_range=">=1.10.0 <2.1.0"),
        _entry(V211, replaces=V210, skip_range=">=2.1.0 <2.1.1"),
    ]

    code, payload, _err = _run_path(tmp_path, capsys, entries, V1109, V211)

    assert code == 0
    assert payload is not None
    assert payload["hops"] == [V210, V211]


def test_path_one_hop_when_the_head_skip_range_covers_the_installed_csv(tmp_path, capsys) -> None:
    entries = [
        _entry(V210, replaces="rhdh-operator.v1.10.6", skip_range=">=1.10.0 <2.1.0"),
        _entry(V211, replaces=V210, skip_range=">=1.10.0 <2.1.1"),
    ]

    code, payload, _err = _run_path(tmp_path, capsys, entries, V1109, V211)

    assert code == 0
    assert payload is not None
    assert payload["hops"] == [V211]


def test_path_fails_when_the_next_hop_is_past_the_target(tmp_path, capsys) -> None:
    entries = [
        _entry(V211, replaces=V210, skip_range=">=2.1.0 <2.1.1"),
        _entry(V212, replaces=V211, skip_range=">=1.10.0 <2.1.2"),
    ]

    code, payload, err = _run_path(tmp_path, capsys, entries, V1109, V211)

    assert code == 1
    assert payload is None
    assert f"next hop {V212} is past the target {V211}" in err


def test_path_fails_when_there_is_no_upgrade_edge(tmp_path, capsys) -> None:
    entries = [
        _entry(V210, replaces="rhdh-operator.v1.10.6", skip_range=">=1.10.0 <2.1.0"),
    ]

    code, payload, err = _run_path(tmp_path, capsys, entries, "rhdh-operator.v1.9.0", V210)

    assert code == 1
    assert payload is None
    assert "no upgrade edge from rhdh-operator.v1.9.0 in fast-2.1" in err


def test_path_uses_a_replaces_edge_without_a_matching_skip_range(tmp_path, capsys) -> None:
    entries = [
        _entry(V210, replaces=V1109, skip_range=">=2.1.0 <2.1.0"),
    ]

    code, payload, _err = _run_path(tmp_path, capsys, entries, V1109, V210)

    assert code == 0
    assert payload is not None
    assert payload["hops"] == [V210]


def test_path_uses_a_skips_edge_without_a_matching_skip_range(tmp_path, capsys) -> None:
    entries = [
        _entry(
            V210,
            replaces="rhdh-operator.v1.10.6",
            skip_range=">=2.1.0 <2.1.0",
            skips=[V1109],
        ),
    ]

    code, payload, _err = _run_path(tmp_path, capsys, entries, V1109, V210)

    assert code == 0
    assert payload is not None
    assert payload["hops"] == [V210]


def test_path_from_equal_to_returns_no_hops(tmp_path, capsys) -> None:
    entries = [_entry(V210, replaces=V1109, skip_range=">=1.10.0 <2.1.0")]

    code, payload, _err = _run_path(tmp_path, capsys, entries, V210, V210)

    assert code == 0
    assert payload is not None
    assert payload["hops"] == []


def test_path_fails_when_the_target_is_not_in_the_channel(tmp_path, capsys) -> None:
    entries = [_entry(V210, replaces=V1109, skip_range=">=1.10.0 <2.1.0")]

    code, payload, err = _run_path(tmp_path, capsys, entries, V1109, V211)

    assert code == 1
    assert payload is None
    assert V211 in err
    assert "not in channel" in err


def test_path_fails_when_the_channel_is_missing(tmp_path, capsys) -> None:
    fbc = _write_fbc(tmp_path, _channel("fast", [_entry(V1109)]))

    code = GRAPH.main(
        [
            "path",
            "--fbc",
            str(fbc),
            "--channel",
            "fast-2.1",
            "--from",
            V1109,
            "--to",
            V211,
        ]
    )

    captured = capsys.readouterr()
    assert code == 1
    assert "fast-2.1" in captured.err


def test_path_stops_on_an_upgrade_loop(tmp_path, capsys) -> None:
    entries = [
        _entry("rhdh-operator.v1.0.0", replaces="rhdh-operator.v2.0.0"),
        _entry("rhdh-operator.v2.0.0", replaces="rhdh-operator.v1.0.0"),
        _entry("rhdh-operator.v3.0.0", replaces="rhdh-operator.v9.9.9"),
    ]

    code, payload, err = _run_path(
        tmp_path,
        capsys,
        entries,
        "rhdh-operator.v1.0.0",
        "rhdh-operator.v3.0.0",
    )

    assert code == 1
    assert payload is None
    assert "loop" in err


@pytest.mark.parametrize(
    ("skip_range", "expected"),
    [
        (">=1.10.0 <2.1.0", True),
        ("<2.1.0", True),
        (">1.10.9", False),
        ("<=1.10.9", True),
        ("=1.10.9", True),
        ("1.10.9", True),
        (">=1.10.0 <=1.10.9", True),
        (">=1.10.0 <2.1.0 garbage", False),
        (">=not-a-version", False),
        (">=1.10.0, <2.1.0", False),
        ("", False),
        ("   ", False),
    ],
)
def test_satisfies_range_edge_cases(skip_range: str, expected: bool) -> None:
    assert GRAPH.satisfies_range((1, 10, 9, 1), skip_range) is expected


def test_satisfies_range_rejects_a_missing_version_or_range() -> None:
    assert GRAPH.satisfies_range(None, ">=1.0.0") is False
    assert GRAPH.satisfies_range((1, 0, 0, 1), None) is False


def test_csv_version_parses_the_suffix_before_the_bare_release() -> None:
    assert GRAPH.csv_version("rhdh-operator.v1.10.9") == (1, 10, 9, 1)
    assert GRAPH.csv_version("rhdh-operator.v1.1.2-0.1714608881.p") == (1, 1, 2, 0)
    assert GRAPH.csv_version("rhdh-operator.v1.1.2") == (1, 1, 2, 1)
    assert GRAPH.csv_version("rhdh-operator.v1.1.2-0.1714608881.p") < GRAPH.csv_version(
        "rhdh-operator.v1.1.2"
    )
    assert GRAPH.csv_version("not-a-csv") is None


def test_fbc_can_be_read_from_stdin(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        "sys.stdin",
        type("Stdin", (), {"read": lambda self: _fbc(_channel("fast", [_entry(V1109)]))})(),
    )

    code = GRAPH.main(["channels", "--fbc", "-", "--channel", "fast"])

    assert code == 0
    assert "fast: head rhdh-operator.v1.10.9" in capsys.readouterr().out
