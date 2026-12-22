#!/usr/bin/env python3
"""Show the RHDH operator OLM channel graph and compute v0 upgrade hops.

The graph comes from one of two sources:

- the Red Hat catalog API (Pyxis), unauthenticated, filtered by package and OCP
  version (`--ocp`, required unless `--fbc` is given);
- a File-Based Catalog rendering, `opm render <IIB image>`, read with `--fbc`
  (a stream of concatenated JSON objects, not a JSON array; `-` reads stdin).

`channels` prints the head and entries of each requested channel. `path` walks
the OLM v0 upgrade graph from an installed CSV to a target CSV: from the
current CSV the candidates are the entries that replace it, list it in `skips`,
or whose `skipRange` contains its version, and the highest-version candidate is
the next hop. The smoke chain uses `path` to approve one InstallPlan per hop,
for example 1.10.9 -> 2.1.0 -> 2.1.1 when the 2.1.1 skipRange starts at 2.1.0.

Requires: Python 3.9+ stdlib only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterator

DEFAULT_PACKAGE = "rhdh"
PAGE_SIZE = 500
TIMEOUT_SECONDS = 30
MAX_HOPS = 20
PYXIS_URL = "https://catalog.redhat.com/api/containers/v1/operators/bundles"
PYXIS_INCLUDE = (
    "data.channel_name,data.csv_name,data.version,data.skip_range,"
    "data.replaces,data.latest_in_channel,data.ocp_version"
)

_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(.*)$")
_CONSTRAINT_RE = re.compile(r"^(>=|<=|>|<|=)?\s*(.+)$")


def log_err(msg: str) -> None:
    print(msg, file=sys.stderr)


class ChannelGraphError(RuntimeError):
    """A fetch or parse failure; the caller reports it and exits 2."""


class NoPathError(RuntimeError):
    """No upgrade path; the caller reports it and exits 1."""


def parse_version(text: Any) -> tuple[int, int, int, int] | None:
    """Parse X.Y.Z into a numeric tuple; a -suffix sorts before the release."""
    if not isinstance(text, str):
        return None
    match = _VERSION_RE.match(text.strip())
    if not match:
        return None
    major, minor, patch = (int(match.group(i)) for i in (1, 2, 3))
    rest = match.group(4)
    if rest and not rest.startswith(("-", "+")):
        return None
    release = 0 if rest.startswith("-") else 1
    return (major, minor, patch, release)


def csv_version(csv: str) -> tuple[int, int, int, int] | None:
    """Version of a CSV name such as rhdh-operator.v1.10.9."""
    if ".v" not in csv:
        return None
    return parse_version(csv.split(".v", 1)[1])


def satisfies_range(version: tuple[int, int, int, int] | None, skip_range: Any) -> bool:
    """Whether version satisfies every space-separated constraint in skip_range.

    An empty or unparsable range matches nothing, so a bad constraint can never
    turn an entry into an upgrade candidate.
    """
    if version is None or not isinstance(skip_range, str):
        return False
    tokens = skip_range.split()
    if not tokens:
        return False
    for token in tokens:
        match = _CONSTRAINT_RE.match(token)
        if not match:
            return False
        op = match.group(1) or "="
        operand = parse_version(match.group(2))
        if operand is None:
            return False
        if op == ">=" and not version >= operand:
            return False
        if op == ">" and not version > operand:
            return False
        if op == "<=" and not version <= operand:
            return False
        if op == "<" and not version < operand:
            return False
        if op == "=" and not version == operand:
            return False
    return True


def make_entry(
    csv: str,
    version: tuple[int, int, int, int] | None,
    skip_range: Any,
    replaces: Any,
    *,
    skips: Any = (),
    latest: bool = False,
) -> dict[str, Any]:
    return {
        "csv": csv,
        "version": version,
        "skipRange": skip_range if isinstance(skip_range, str) else "",
        "replaces": replaces if isinstance(replaces, str) else "",
        "skips": tuple(skips),
        "latestInChannel": bool(latest),
    }


def _entry_sort_key(entry: dict[str, Any]) -> tuple[bool, tuple[int, ...]]:
    version = entry.get("version")
    return (version is None, version or (0, 0, 0, 0))


def _head_key(entry: dict[str, Any]) -> tuple[int, ...]:
    return entry.get("version") or (-1, -1, -1, -1)


def _dedupe_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per CSV, keeping source order; a duplicate can only add facts."""
    by_csv: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for entry in entries:
        current = by_csv.get(entry["csv"])
        if current is None:
            by_csv[entry["csv"]] = entry
            order.append(entry["csv"])
            continue
        if entry["latestInChannel"]:
            current["latestInChannel"] = True
        if not current["skipRange"] and entry["skipRange"]:
            current["skipRange"] = entry["skipRange"]
        if not current["replaces"] and entry["replaces"]:
            current["replaces"] = entry["replaces"]
        if not current["skips"] and entry["skips"]:
            current["skips"] = entry["skips"]
    return [by_csv[csv] for csv in order]


def channel_head(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pyxis latest_in_channel when any entry carries it, else highest version."""
    flagged = [entry for entry in entries if entry["latestInChannel"]]
    if flagged:
        return max(flagged, key=_head_key)
    versioned = [entry for entry in entries if entry.get("version") is not None]
    if versioned:
        return max(versioned, key=_head_key)
    return entries[0] if entries else None


def build_channel(name: str, entries: list[dict[str, Any]]) -> dict[str, Any]:
    entries = _dedupe_entries(entries)
    return {
        "name": name,
        "entries": sorted(entries, key=_entry_sort_key),
        "head": channel_head(entries),
    }


def pyxis_url(package: str, ocp: str, page: int, page_size: int = PAGE_SIZE) -> str:
    query = urllib.parse.urlencode(
        {
            "filter": f"package=={package};ocp_version=={ocp}",
            "page_size": page_size,
            "page": page,
            "include": PYXIS_INCLUDE,
        }
    )
    return f"{PYXIS_URL}?{query}"


def fetch_json(url: str) -> Any:
    """Fetch one HTTPS URL as JSON."""
    if not url.startswith("https://"):
        raise ChannelGraphError(f"refusing non-HTTPS URL: {url}")
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            raw = response.read()
    except (urllib.error.URLError, OSError) as exc:
        raise ChannelGraphError(f"fetch failed: {url}: {exc}") from exc
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ChannelGraphError(f"invalid JSON from {url}: {exc}") from exc


def _pyxis_entry(row: dict[str, Any]) -> dict[str, Any] | None:
    csv = row.get("csv_name")
    if not isinstance(csv, str) or not csv:
        return None
    return make_entry(
        csv,
        csv_version(csv) or parse_version(row.get("version")),
        row.get("skip_range"),
        row.get("replaces"),
        latest=row.get("latest_in_channel") is True,
    )


def load_pyxis(
    package: str,
    ocp: str,
    *,
    fetch: Callable[[str], Any] | None = None,
    page_size: int = PAGE_SIZE,
) -> list[dict[str, Any]]:
    """Read every page of the Pyxis bundles endpoint into channels."""
    fetch = fetch or fetch_json
    by_channel: dict[str, list[dict[str, Any]]] = {}
    page = 0
    while True:
        payload = fetch(pyxis_url(package, ocp, page, page_size))
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise ChannelGraphError("unexpected Pyxis response: missing data list")
        rows = payload["data"]
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = row.get("channel_name")
            entry = _pyxis_entry(row)
            if not isinstance(name, str) or not name or entry is None:
                continue
            by_channel.setdefault(name, []).append(entry)
        if len(rows) < page_size:
            break
        page += 1
    return [build_channel(name, entries) for name, entries in by_channel.items()]


def iter_json_objects(text: str) -> Iterator[Any]:
    """Yield the concatenated JSON values of an `opm render` stream."""
    decoder = json.JSONDecoder()
    index = 0
    while index < len(text):
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            return
        try:
            value, end = decoder.raw_decode(text, index)
        except json.JSONDecodeError as exc:
            raise ChannelGraphError(f"invalid FBC JSON at offset {index}: {exc}") from exc
        yield value
        index = end


def parse_fbc(text: str, package: str) -> list[dict[str, Any]]:
    """Channels of one package from an `opm render` stream."""
    by_channel: dict[str, list[dict[str, Any]]] = {}
    for obj in iter_json_objects(text):
        if not isinstance(obj, dict):
            continue
        if obj.get("schema") != "olm.channel" or obj.get("package") != package:
            continue
        name = obj.get("name")
        raw_entries = obj.get("entries")
        if not isinstance(name, str) or not name or not isinstance(raw_entries, list):
            continue
        entries = by_channel.setdefault(name, [])
        for raw in raw_entries:
            if not isinstance(raw, dict):
                continue
            csv = raw.get("name")
            if not isinstance(csv, str) or not csv:
                continue
            skips = raw.get("skips")
            entries.append(
                make_entry(
                    csv,
                    csv_version(csv),
                    raw.get("skipRange"),
                    raw.get("replaces"),
                    skips=[item for item in skips if isinstance(item, str)]
                    if isinstance(skips, list)
                    else (),
                )
            )
    return [build_channel(name, entries) for name, entries in by_channel.items()]


def load_fbc(path: str, package: str) -> list[dict[str, Any]]:
    if path == "-":
        text = sys.stdin.read()
    else:
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            raise ChannelGraphError(f"cannot read FBC file {path}: {exc}") from exc
    return parse_fbc(text, package)


def find_channel(channels: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    for channel in channels:
        if channel["name"] == name:
            return channel
    return None


def next_hop(channel: dict[str, Any], current_csv: str) -> dict[str, Any] | None:
    """Highest-version entry OLM v0 can move to from current_csv."""
    current_version = csv_version(current_csv)
    if current_version is None:
        raise ChannelGraphError(f"cannot parse a version from CSV {current_csv}")
    candidates = []
    for entry in channel["entries"]:
        if entry["csv"] == current_csv or entry.get("version") is None:
            continue
        if (
            entry["replaces"] == current_csv
            or current_csv in entry["skips"]
            or satisfies_range(current_version, entry["skipRange"])
        ):
            candidates.append(entry)
    if not candidates:
        return None
    return max(candidates, key=_head_key)


def compute_path(channel: dict[str, Any], from_csv: str, to_csv: str) -> list[str]:
    """OLM v0 hops from from_csv to to_csv within one channel."""
    target = next((entry for entry in channel["entries"] if entry["csv"] == to_csv), None)
    if target is None:
        raise NoPathError(f"target {to_csv} is not in channel {channel['name']}")
    if from_csv == to_csv:
        return []
    if csv_version(from_csv) is None:
        raise ChannelGraphError(f"cannot parse a version from CSV {from_csv}")
    if target.get("version") is None:
        raise ChannelGraphError(f"cannot parse a version from CSV {to_csv}")

    hops: list[str] = []
    visited = {from_csv}
    current = from_csv
    while current != to_csv:
        if len(hops) >= MAX_HOPS:
            raise NoPathError(f"more than {MAX_HOPS} hops from {from_csv} to {to_csv}")
        nxt = next_hop(channel, current)
        if nxt is None:
            raise NoPathError(f"no upgrade edge from {current} in {channel['name']}")
        if nxt["csv"] == to_csv:
            hops.append(nxt["csv"])
            return hops
        if nxt["version"] > target["version"]:
            raise NoPathError(f"next hop {nxt['csv']} is past the target {to_csv}")
        if nxt["csv"] in visited:
            raise NoPathError(f"upgrade loop at {nxt['csv']} in {channel['name']}")
        hops.append(nxt["csv"])
        visited.add(nxt["csv"])
        current = nxt["csv"]
    return hops


def channel_payload(channel: dict[str, Any]) -> dict[str, Any]:
    head = channel.get("head")
    return {
        "channel": channel["name"],
        "head": head["csv"] if head else None,
        "entries": [
            {
                "csv": entry["csv"],
                "skipRange": entry["skipRange"],
                "replaces": entry["replaces"],
                "skips": list(entry["skips"]),
                "latestInChannel": entry["latestInChannel"],
            }
            for entry in channel["entries"]
        ],
    }


def print_channel(channel: dict[str, Any]) -> None:
    head = channel.get("head")
    print(f"{channel['name']}: head {head['csv'] if head else 'none'}")
    for entry in channel["entries"]:
        print(
            f'  {entry["csv"]}  skipRange="{entry["skipRange"]}"'
            f"  replaces={entry['replaces'] or '-'}"
        )


def _add_source_args(parser: argparse.ArgumentParser) -> None:
    # Channel entries differ per OCP minor, so the source is never defaulted.
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--ocp",
        metavar="X.Y",
        help="OCP minor of the cluster, for the Pyxis source (e.g. 4.21)",
    )
    source.add_argument(
        "--fbc",
        metavar="FILE",
        help="opm render output to read instead of Pyxis ('-' for stdin)",
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Show the RHDH operator OLM channel graph and compute upgrade hops.",
    )
    parser.add_argument(
        "--package",
        default=DEFAULT_PACKAGE,
        help=f"Operator package name (default: {DEFAULT_PACKAGE})",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    channels = subparsers.add_parser("channels", help="Print channel heads and entries")
    _add_source_args(channels)
    channels.add_argument(
        "--package",
        default=argparse.SUPPRESS,
        help=f"Operator package name (default: {DEFAULT_PACKAGE})",
    )
    channels.add_argument(
        "--channel",
        dest="channels",
        action="append",
        required=True,
        metavar="NAME",
        help="Channel to show; repeat for several",
    )
    channels.add_argument("--json", action="store_true", dest="as_json", help="JSON on stdout")

    path = subparsers.add_parser("path", help="Compute OLM v0 hops to a target CSV")
    _add_source_args(path)
    path.add_argument(
        "--package",
        default=argparse.SUPPRESS,
        help=f"Operator package name (default: {DEFAULT_PACKAGE})",
    )
    path.add_argument("--channel", required=True, metavar="NAME", help="Channel to walk")
    path.add_argument("--from", dest="from_csv", required=True, metavar="CSV", help="Installed CSV")
    path.add_argument("--to", dest="to_csv", required=True, metavar="CSV", help="Target CSV")
    path.add_argument("--json", action="store_true", dest="as_json", help="JSON on stdout")
    return parser.parse_args(argv)


def _load_channels(args: argparse.Namespace) -> tuple[list[dict[str, Any]], str]:
    if args.fbc:
        return load_fbc(args.fbc, args.package), "fbc"
    return load_pyxis(args.package, args.ocp), "pyxis"


def run_channels(args: argparse.Namespace, channels: list[dict[str, Any]], source: str) -> int:
    selected = []
    missing = []
    for name in args.channels:
        channel = find_channel(channels, name)
        if channel is None:
            missing.append(name)
        else:
            selected.append(channel)
    if args.as_json:
        payload = {
            "package": args.package,
            "source": source,
            "channels": [channel_payload(channel) for channel in selected],
            "missing": missing,
        }
        json.dump(payload, sys.stdout)
        sys.stdout.write("\n")
    else:
        for channel in selected:
            print_channel(channel)
        for name in missing:
            log_err(f"channel {name} not found")
    return 1 if missing else 0


def run_path(args: argparse.Namespace, channels: list[dict[str, Any]]) -> int:
    channel = find_channel(channels, args.channel)
    if channel is None:
        log_err(f"channel {args.channel} not found")
        return 1
    try:
        hops = compute_path(channel, args.from_csv, args.to_csv)
    except NoPathError as exc:
        log_err(str(exc))
        return 1
    except ChannelGraphError as exc:
        log_err(str(exc))
        return 2
    if args.as_json:
        payload = {
            "channel": args.channel,
            "from": args.from_csv,
            "to": args.to_csv,
            "hops": hops,
            "ok": True,
        }
        json.dump(payload, sys.stdout)
        sys.stdout.write("\n")
    else:
        for hop in hops:
            print(hop)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        channels, source = _load_channels(args)
    except ChannelGraphError as exc:
        log_err(str(exc))
        return 2
    if args.command == "channels":
        return run_channels(args, channels, source)
    return run_path(args, channels)


if __name__ == "__main__":
    sys.exit(main())
