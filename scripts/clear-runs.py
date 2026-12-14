#!/usr/bin/env python3
"""Clear stored Tracerator runs and derived artifacts on the host.

Shell access is the authorization. This script does not read
TRACERATOR_ADMIN_TOKEN. The web route POST /admin/clear does.

Examples:
  python scripts/clear-runs.py --dry-run
  python scripts/clear-runs.py
  python scripts/clear-runs.py --expire
  docker compose -f docker-compose.prod.yml exec app python scripts/clear-runs.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import storage  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would be removed.",
    )
    parser.add_argument(
        "--expire",
        action="store_true",
        help="Delete runs older than TRACERATOR_RUN_RETENTION_SECONDS.",
    )
    parser.add_argument(
        "--older-than-seconds",
        type=int,
        default=None,
        help="Delete runs older than this many seconds.",
    )
    args = parser.parse_args(argv)

    if args.expire and args.older_than_seconds is not None:
        print("Use either --expire or --older-than-seconds.", file=sys.stderr)
        return 2
    if args.older_than_seconds is not None and args.older_than_seconds <= 0:
        print("--older-than-seconds must be positive.", file=sys.stderr)
        return 2

    try:
        if args.expire or args.older_than_seconds is not None:
            retention = args.older_than_seconds
            if args.expire:
                retention = storage.run_retention_seconds()
                if retention <= 0:
                    print(
                        "Retention is disabled. Set TRACERATOR_RUN_RETENTION_SECONDS "
                        "or pass --older-than-seconds.",
                        file=sys.stderr,
                    )
                    return 2
            result = storage.expire_old_runs(
                retention_seconds=retention,
                dry_run=args.dry_run,
            )
        else:
            if not args.dry_run:
                print("Clearing all stored runs and derived artifacts.", file=sys.stderr)
            result = storage.clear_stored_runs(dry_run=args.dry_run)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
