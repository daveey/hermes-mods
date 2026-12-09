"""Retired Inbox migration entry point. Local database imports are disabled."""
import argparse


def backfill(home, *, apply=False, online=False, quiet_seconds=2.0):
    raise RuntimeError("Inbox SQLite migration is retired; use the canonical Aurora Control Plane store")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--online', action='store_true')
    parser.add_argument('--quiet-seconds', type=float, default=2.0)
    args = parser.parse_args()
    parser.exit(1, "Inbox SQLite migration is retired; use the canonical Aurora Control Plane store\n")
