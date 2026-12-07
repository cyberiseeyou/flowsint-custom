"""Backfill node source URLs from record Documents (Track I1).

Run inside the flowsint API container (or any environment
where ``flowsint_core`` imports and Neo4j is reachable):

    python scripts/backfill_source_urls.py --sketch-id <id> [--dry-run]

Derives ``source_url`` / ``source_urls`` /
``source_url_by_enricher`` for nodes whose record Documents
already carry the record URL, so direct-fetch works on
sketches built before source-URL persistence. Idempotent:
re-running writes nothing once URLs are in place. Prints the
derivation report as JSON.
"""
from __future__ import annotations

import argparse
import json
import sys


def main() -> int:
    """Parse args, run the backfill, print the report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sketch-id", required=True, help="Sketch to backfill")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Derive and report without writing",
    )
    args = parser.parse_args()

    from flowsint_core.core.graph import create_graph_service
    from flowsint_core.core.services.source_url_backfill import (
        backfill_sketch_source_urls,
    )

    graph_service = create_graph_service(sketch_id=args.sketch_id)
    report = backfill_sketch_source_urls(
        graph_service, dry_run=args.dry_run
    )
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
