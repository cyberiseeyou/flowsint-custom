"""Backfill the global-entity registry from existing sketch graphs.

Dry-run by default: reports how many identifiers would be
registered and which cross-sketch overlaps would surface as
review leads. Nothing merges automatically, ever -- overlaps are
investigator review leads (merges stay review-first). Pass
``--apply`` to write GlobalEntity/InvestigationEntity rows
(idempotent: re-running links nothing twice).

Usage (inside the API/Celery environment, DATABASE_URL and
NEO4J_* set)::

    python scripts/backfill_global_entities.py            # dry-run
    python scripts/backfill_global_entities.py --apply
    python scripts/backfill_global_entities.py --sketch-id <uuid>
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional
from uuid import UUID

for _rel in ("flowsint-core/src", "flowsint-types/src"):
    _p = str(Path(__file__).resolve().parents[1] / _rel)
    if _p not in sys.path:
        sys.path.insert(0, _p)


def node_dict_from_row(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Normalize one repository graph row to a register_node dict.

    Args:
        row: ``{id, labels, data}`` repository node row (or an
            already-normalized ``{uuid, label, type, props}``).

    Returns:
        Normalized node dict, or None for deleted/merged nodes.
    """
    if "props" in row and "uuid" in row:
        node = dict(row)
        props = node.get("props") or {}
    else:
        from flowsint_core.core.graph.hooks import (
            GlobalEntityRegistrar,
            normalize_repository_props,
        )

        props = normalize_repository_props(row.get("data") or row)
        node_uuid = str(props.get("uuid") or "")
        if not node_uuid:
            return None
        labels = row.get("labels") or []
        if labels and not props.get("nodeType"):
            props = {**props, "nodeType": labels[0]}
        node = GlobalEntityRegistrar.node_dict(node_uuid, props)
    if props.get("deleted_at") or props.get("merged_into"):
        return None
    if str(props.get("status") or "").lower() == "merged":
        return None
    return node


def collect_plan(
    sketches: Iterable[Dict[str, Any]],
    graph_loader: Callable[[str], Dict[str, Any]],
) -> Dict[str, Any]:
    """Build the backfill plan without writing anything.

    Args:
        sketches: ``{id, investigation_id}`` dicts to scan.
        graph_loader: sketch_id str -> ``{nodes: [...]}`` graph.

    Returns:
        Plan dict: per-sketch node/identifier counts, total
        identifiers, and cross-sketch overlap review leads
        (identifier seen in >1 sketch; never auto-merged).
    """
    from flowsint_core.core.services.global_entities import (
        identifiers_from_node,
    )

    per_sketch: List[Dict[str, Any]] = []
    seen_in: Dict[tuple, set] = defaultdict(set)
    total_identifiers = 0
    entries: List[Dict[str, Any]] = []
    for sketch in sketches:
        sketch_id = str(sketch["id"])
        graph = graph_loader(sketch_id) or {}
        nodes = [
            n for n in (node_dict_from_row(r)
                        for r in graph.get("nodes", []))
            if n is not None
        ]
        count = 0
        for node in nodes:
            idents = identifiers_from_node(node)
            count += len(idents)
            for ident in idents:
                seen_in[(ident["kind"], ident["normalized"])].add(sketch_id)
            if idents:
                entries.append({
                    "sketch_id": sketch_id,
                    "investigation_id": sketch.get("investigation_id"),
                    "node": node,
                })
        total_identifiers += count
        per_sketch.append({
            "sketch_id": sketch_id,
            "nodes": len(nodes),
            "identifiers": count,
        })
    leads = [
        {"kind": kind, "normalized": normalized,
         "sketch_ids": sorted(ids)}
        for (kind, normalized), ids in sorted(seen_in.items())
        if len(ids) > 1
    ]
    return {
        "sketches": per_sketch,
        "total_identifiers": total_identifiers,
        "entries": entries,
        "overlap_review_leads": leads,
    }


def run_backfill(
    db: Any,
    sketches: Iterable[Dict[str, Any]],
    graph_loader: Callable[[str], Dict[str, Any]],
    apply: bool = False,
) -> Dict[str, Any]:
    """Plan (and optionally apply) the registry backfill.

    Args:
        db: SQLAlchemy session (only touched when apply=True).
        sketches: Sketch dicts to scan.
        graph_loader: sketch_id str -> graph dict.
        apply: False = dry-run (default, no writes); True =
            register every planned node and commit once.

    Returns:
        Summary dict (plan minus raw entries) with ``applied``
        and, when applied, ``registered`` identifier count.
        Overlaps are reported as review leads only.
    """
    plan = collect_plan(sketches, graph_loader)
    summary = {
        "dry_run": not apply,
        "sketches": plan["sketches"],
        "total_identifiers": plan["total_identifiers"],
        "overlap_review_leads": plan["overlap_review_leads"],
        "auto_merge": False,
    }
    if not apply:
        return summary
    from flowsint_core.core.services.global_entities import (
        GlobalEntityService,
    )

    service = GlobalEntityService(db)
    registered = 0
    for entry in plan["entries"]:
        inv = entry.get("investigation_id")
        registered += len(service.register_node(
            entry["node"],
            UUID(entry["sketch_id"]),
            investigation_id=UUID(str(inv)) if inv else None,
        ))
    db.commit()
    summary["registered"] = registered
    return summary


def main(argv: Optional[List[str]] = None) -> int:
    """CLI entry point; dry-run unless --apply is given."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="write registry rows (default: dry-run)")
    parser.add_argument("--sketch-id", default=None,
                        help="limit to one sketch UUID")
    args = parser.parse_args(argv)

    from flowsint_core.core.graph.repository import Neo4jGraphRepository
    from flowsint_core.core.models import Sketch
    from flowsint_core.core.postgre_db import SessionLocal

    db = SessionLocal()
    try:
        query = db.query(Sketch)
        if args.sketch_id:
            query = query.filter(Sketch.id == UUID(args.sketch_id))
        sketches = [
            {"id": str(s.id),
             "investigation_id": str(s.investigation_id)
             if s.investigation_id else None}
            for s in query.all()
        ]
        repository = Neo4jGraphRepository()
        summary = run_backfill(
            db, sketches,
            lambda sid: repository.get_sketch_graph(sid),
            apply=args.apply,
        )
    finally:
        db.close()
    print(json.dumps(summary, indent=2))
    if summary["dry_run"]:
        print("DRY-RUN: no rows written. Re-run with --apply to "
              "register. Overlaps are review leads; nothing "
              "auto-merges.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
