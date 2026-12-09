"""Retired historical Slack workspace SQLite backfill.

Snapshot and online backfill both refuse without accessing the source or CP.
The live Slack workspace store is unaffected.
"""
from __future__ import annotations

import argparse
from pathlib import Path

_RETIRED = 'Historical Slack workspace SQLite backfill is retired'


def online_backfill(home, *, apply=False, quiet_seconds=2.0):
    """Refuse the former online catch-up, including dry runs."""
    raise RuntimeError(_RETIRED)


def backfill(home, *, apply=False, online=False, quiet_seconds=2.0):
    """Refuse the former snapshot or online backfill, including dry runs."""
    raise RuntimeError(_RETIRED)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path, required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--online', action='store_true')
    parser.add_argument('--quiet-seconds', type=float, default=2.0)
    args = parser.parse_args()
    try:
        backfill(args.home, apply=args.apply, online=args.online, quiet_seconds=args.quiet_seconds)
    except RuntimeError as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
