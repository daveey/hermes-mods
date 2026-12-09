"""Retired historical merge-queue SQLite backfill.

Dry-run, commit, and verify modes refuse without accessing the source or CP.
The live merge-queue history store is unaffected.
"""
from __future__ import annotations

import argparse
from pathlib import Path

_RETIRED = 'Historical merge-queue SQLite backfill is retired'


def transfer(source, target, *, commit=False, verify=False):
    """Refuse historical transfers before using either supplied connection."""
    raise RuntimeError(_RETIRED)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sqlite', required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--commit', action='store_true')
    mode.add_argument('--verify', action='store_true')
    parser.parse_args()
    parser.exit(1, f'{_RETIRED}\n')


if __name__ == '__main__':
    main()
