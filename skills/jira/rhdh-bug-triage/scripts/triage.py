#!/usr/bin/env python3
"""Read-only triage entry point. All Jira comments remain local drafts."""


def main() -> int:
    from bugtriage.cli import main as cli_main

    return cli_main()


if __name__ == "__main__":
    raise SystemExit(main())
