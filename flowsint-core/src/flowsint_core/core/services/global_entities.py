"""Global entities: cross-investigation identifier registry.

One canonical row per normalized identifier (phone digits, email,
name, username, domain) with links to every sketch occurrence, so
"have we seen this person/number before, and where?" is one query
instead of a graph scan. Overlaps are reported for investigator
review — nothing merges automatically (merges stay review-first).
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Optional, Sequence
from uuid import UUID

_DIGITS_RE = re.compile(r"\D+")
_WS_RE = re.compile(r"\s+")
IDENTIFIER_KINDS = ("phone", "email", "name", "username", "domain", "other")


def normalize_phone(value: str) -> str:
    """Normalize a phone to digits, dropping a leading US country code.

    Args:
        value: Raw phone string in any format.

    Returns:
        10-digit national number when possible, else all digits.
    """
    digits = _DIGITS_RE.sub("", value or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def normalize_email(value: str) -> str:
    """Normalize an email to trimmed lowercase.

    Args:
        value: Raw email string.

    Returns:
        Canonical email (plus-tags preserved: they can be distinct
        investigative identifiers).
    """
    return (value or "").strip().lower()


def normalize_name(value: str) -> str:
    """Normalize a person name for matching.

    Lowercases, strips accents/punctuation, collapses whitespace,
    and sorts nothing — token order is preserved so "Smith John"
    stays distinct from "John Smith" pending review.

    Args:
        value: Raw name string.

    Returns:
        Canonical name string.
    """
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^a-zA-Z0-9 ]+", " ", text.lower())
    return _WS_RE.sub(" ", text).strip()


def normalize_identifier(kind: str, value: str) -> str:
    """Normalize an identifier according to its kind.

    Args:
        kind: phone/email/name/username/domain/other.
        value: Raw identifier value.

    Returns:
        Canonical form; empty string when nothing usable remains.
    """
    kind = (kind or "other").strip().lower()
    if kind == "phone":
        return normalize_phone(value)
    if kind == "email":
        return normalize_email(value)
    if kind == "name":
        return normalize_name(value)
    if kind == "username":
        return (value or "").strip().lstrip("@").lower()
    if kind == "domain":
        text = (value or "").strip().lower()
        text = re.sub(r"^https?://", "", text)
        return text.split("/")[0].removeprefix("www.")
    return _WS_RE.sub(" ", (value or "").strip().lower())


def infer_kind(value: str) -> str:
    """Infer identifier kind from a raw value's shape.

    Args:
        value: Raw identifier.

    Returns:
        phone/email/domain/name best guess.
    """
    text = (value or "").strip()
    if "@" in text and "." in text.split("@")[-1]:
        return "email"
    digits = _DIGITS_RE.sub("", text)
    if len(digits) >= 7 and len(digits) >= len(text) - 6:
        return "phone"
    if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", text.lower()):
        return "domain"
    return "name"


def identifiers_from_node(node: Dict[str, Any]) -> List[Dict[str, str]]:
    """Extract (kind, raw value) identifier pairs from a graph node.

    Reads the normalized node shape (label/type/props). Phone and
    email props may be lists. Person nodes contribute their name;
    phone/email/domain/username nodes contribute their label.

    Args:
        node: Normalized node dict.

    Returns:
        List of ``{kind, value, normalized}`` with empties dropped.
    """
    props = node.get("props") or {}
    node_type = str(node.get("type") or "").lower()
    pairs: List[tuple[str, str]] = []

    def add(kind: str, value: Any) -> None:
        """Append scalar/list values as identifier pairs."""
        if isinstance(value, (list, tuple)):
            for item in value:
                add(kind, item)
        elif value:
            pairs.append((kind, str(value)))

    if node_type == "individual":
        add("name", props.get("full_name") or node.get("label"))
    elif node_type in ("phone", "email", "domain", "username"):
        add(node_type, node.get("label"))
    for key in ("phone", "phones", "phone_number", "phone_numbers", "cell"):
        add("phone", props.get(key))
    for key in ("email", "emails", "email_address"):
        add("email", props.get(key))
    for key in ("username", "usernames", "handle"):
        add("username", props.get(key))

    seen = set()
    out: List[Dict[str, str]] = []
    for kind, value in pairs:
        normalized = normalize_identifier(kind, value)
        if not normalized or (kind, normalized) in seen:
            continue
        if kind == "phone" and len(normalized) < 7:
            continue
        seen.add((kind, normalized))
        out.append({"kind": kind, "value": value, "normalized": normalized})
    return out


class GlobalEntityService:
    """Registry operations over GlobalEntity/InvestigationEntity rows."""

    def __init__(self, db: Any) -> None:
        """Initialize with a SQLAlchemy session.

        Args:
            db: SQLAlchemy session (caller owns commit for batches;
                single operations commit here).
        """
        self._db = db

    def get_or_create(
        self, kind: str, value: str, display_label: Optional[str] = None,
        entity_type: Optional[str] = None,
    ) -> Optional[Any]:
        """Fetch or create the canonical entity for an identifier.

        Args:
            kind: Identifier kind.
            value: Raw identifier value.
            display_label: Human label to store on first creation.
            entity_type: Graph node type, when known.

        Returns:
            GlobalEntity row, or None when the value normalizes empty.
        """
        from ..models import GlobalEntity

        normalized = normalize_identifier(kind, value)
        if not normalized:
            return None
        kind = (kind or "other").strip().lower()
        row = (
            self._db.query(GlobalEntity)
            .filter_by(identifier_kind=kind, normalized_identifier=normalized)
            .first()
        )
        if row is None:
            row = GlobalEntity(
                identifier_kind=kind,
                normalized_identifier=normalized,
                display_label=display_label or value,
                entity_type=entity_type,
                aliases=[value] if value and value != normalized else [],
            )
            self._db.add(row)
            self._db.flush()
        elif value and value not in (row.aliases or []) and value != normalized:
            row.aliases = list(row.aliases or []) + [value]
        return row

    def link_to_sketch(
        self,
        entity: Any,
        sketch_id: UUID,
        investigation_id: Optional[UUID] = None,
        node_uuid: Optional[str] = None,
        node_label: Optional[str] = None,
        node_type: Optional[str] = None,
    ) -> Any:
        """Link an entity to a sketch occurrence (idempotent).

        Args:
            entity: GlobalEntity row.
            sketch_id: Sketch where the identifier was seen.
            investigation_id: Owning investigation, when known.
            node_uuid: Graph node uuid of the occurrence.
            node_label: Node label at link time.
            node_type: Node type at link time.

        Returns:
            InvestigationEntity row (existing or newly created).
        """
        from ..models import InvestigationEntity

        row = (
            self._db.query(InvestigationEntity)
            .filter_by(
                global_entity_id=entity.id,
                sketch_id=sketch_id,
                node_uuid=node_uuid,
            )
            .first()
        )
        if row is None:
            row = InvestigationEntity(
                global_entity_id=entity.id,
                investigation_id=investigation_id,
                sketch_id=sketch_id,
                node_uuid=node_uuid,
                node_label=node_label,
                node_type=node_type,
            )
            self._db.add(row)
            self._db.flush()
        return row

    def register_node(
        self,
        node: Dict[str, Any],
        sketch_id: UUID,
        investigation_id: Optional[UUID] = None,
    ) -> List[Dict[str, Any]]:
        """Register every identifier on a node and link the occurrence.

        Args:
            node: Normalized node dict.
            sketch_id: Sketch containing the node.
            investigation_id: Owning investigation, when known.

        Returns:
            Registered identifier dicts with entity ids.
        """
        registered = []
        for ident in identifiers_from_node(node):
            entity = self.get_or_create(
                ident["kind"], ident["value"],
                display_label=str(node.get("label") or ident["value"]),
                entity_type=str(node.get("type") or "") or None,
            )
            if entity is None:
                continue
            self.link_to_sketch(
                entity, sketch_id, investigation_id,
                node_uuid=str(node.get("uuid") or "") or None,
                node_label=str(node.get("label") or "") or None,
                node_type=str(node.get("type") or "") or None,
            )
            registered.append({**ident, "entity_id": str(entity.id)})
        return registered

    def previously_seen(
        self, kind: str, value: str, exclude_sketch_id: Optional[UUID] = None
    ) -> Dict[str, Any]:
        """Look up where an identifier was seen before.

        Args:
            kind: Identifier kind (or ``auto`` to infer).
            value: Raw identifier value.
            exclude_sketch_id: Sketch to omit (the current one).

        Returns:
            ``{found, entity, occurrences: [...]}`` — occurrences
            carry sketch/investigation/node refs for deep-linking.
        """
        from ..models import GlobalEntity, InvestigationEntity

        if kind == "auto":
            kind = infer_kind(value)
        normalized = normalize_identifier(kind, value)
        entity = (
            self._db.query(GlobalEntity)
            .filter_by(identifier_kind=kind, normalized_identifier=normalized)
            .first()
        )
        if entity is None:
            return {"found": False, "kind": kind, "normalized": normalized,
                    "entity": None, "occurrences": []}
        query = self._db.query(InvestigationEntity).filter_by(
            global_entity_id=entity.id
        )
        if exclude_sketch_id is not None:
            query = query.filter(
                InvestigationEntity.sketch_id != exclude_sketch_id
            )
        occurrences = [
            {
                "sketch_id": str(row.sketch_id),
                "investigation_id": str(row.investigation_id) if row.investigation_id else None,
                "node_uuid": row.node_uuid,
                "node_label": row.node_label,
                "node_type": row.node_type,
                "first_seen_at": row.first_seen_at.isoformat() if row.first_seen_at else None,
                "last_seen_at": row.last_seen_at.isoformat() if row.last_seen_at else None,
            }
            for row in query.all()
        ]
        return {
            "found": True,
            "kind": kind,
            "normalized": normalized,
            "entity": {
                "id": str(entity.id),
                "display_label": entity.display_label,
                "entity_type": entity.entity_type,
                "aliases": list(entity.aliases or []),
                "merged_into_id": str(entity.merged_into_id) if entity.merged_into_id else None,
            },
            "occurrences": occurrences,
        }

    def find_overlaps(
        self, sketch_id: UUID, limit: int = 100
    ) -> List[Dict[str, Any]]:
        """Entities in one sketch that also appear in other sketches.

        Args:
            sketch_id: Sketch to check.
            limit: Maximum overlaps returned.

        Returns:
            Overlap dicts sorted by other-sketch count descending.
            Review-first: overlaps are leads, never auto-merges.
        """
        from ..models import GlobalEntity, InvestigationEntity

        mine = {
            row.global_entity_id
            for row in self._db.query(InvestigationEntity)
            .filter_by(sketch_id=sketch_id).all()
        }
        overlaps: List[Dict[str, Any]] = []
        for entity_id in mine:
            others = (
                self._db.query(InvestigationEntity)
                .filter(
                    InvestigationEntity.global_entity_id == entity_id,
                    InvestigationEntity.sketch_id != sketch_id,
                )
                .all()
            )
            if not others:
                continue
            entity = self._db.query(GlobalEntity).filter_by(id=entity_id).first()
            overlaps.append({
                "entity_id": str(entity_id),
                "kind": entity.identifier_kind if entity else None,
                "normalized": entity.normalized_identifier if entity else None,
                "display_label": entity.display_label if entity else None,
                "other_sketch_ids": sorted({str(r.sketch_id) for r in others}),
                "other_investigation_ids": sorted(
                    {str(r.investigation_id) for r in others if r.investigation_id}
                ),
                "occurrence_count": len(others),
            })
        overlaps.sort(key=lambda o: -o["occurrence_count"])
        return overlaps[:limit]
