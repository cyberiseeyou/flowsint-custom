"""Evidence integrity hashing and archive manifests.

SHA-256 over a canonical JSON encoding of the evidence payload so
the same record always hashes identically regardless of dict key
order. The hash is stamped into ``EvidenceRecord.outcome`` at
creation (see evidence_service) — no schema change needed, and the
hash travels with exports. Hashing never mutates investigative
data; it only annotates.
"""
from __future__ import annotations

import hashlib
import io
import json
import zipfile
from typing import Any, Dict, Mapping, Optional, Sequence

HASH_KEY = "content_sha256"


def canonical_json(payload: Any) -> bytes:
    """Encode a payload as canonical JSON bytes.

    Args:
        payload: JSON-serializable value (non-serializable values are
            stringified deterministically via ``default=str``).

    Returns:
        UTF-8 bytes with sorted keys and no insignificant whitespace.
    """
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    """Return the SHA-256 hex digest of raw bytes.

    Args:
        data: Bytes to hash.

    Returns:
        Lowercase hex digest (64 chars).
    """
    return hashlib.sha256(data).hexdigest()


def hash_payload(payload: Any) -> str:
    """Return the SHA-256 of a payload's canonical JSON encoding.

    Args:
        payload: JSON-serializable evidence payload.

    Returns:
        Lowercase hex digest.
    """
    return sha256_hex(canonical_json(payload))


def evidence_payload(record: Any) -> Dict[str, Any]:
    """Build the hashable payload dict from an EvidenceRecord-like object.

    Works with ORM rows and plain mappings. Excludes the hash itself
    and volatile fields (ids of links, refresh timestamps) so the
    digest covers content: title, source, urls, description,
    payload reference, and outcome minus any prior hash.

    Args:
        record: Object or mapping with evidence fields.

    Returns:
        Plain dict suitable for :func:`hash_payload`.
    """
    def get(name: str) -> Any:
        """Read a field from a mapping or object."""
        if isinstance(record, Mapping):
            return record.get(name)
        return getattr(record, name, None)

    outcome = dict(get("outcome") or {})
    outcome.pop(HASH_KEY, None)
    collected = get("collected_at")
    return {
        "sketch_id": str(get("sketch_id")) if get("sketch_id") else None,
        "title": get("title"),
        "source_type": get("source_type"),
        "source_url": get("source_url"),
        "source_urls": list(get("source_urls") or []),
        "payload_ref": get("payload_ref"),
        "description": get("description"),
        "collected_at": collected.isoformat() if hasattr(collected, "isoformat") else collected,
        "outcome": outcome,
    }


def stamp_evidence_hash(record: Any) -> str:
    """Compute and store the content hash on a record's outcome.

    Args:
        record: EvidenceRecord (or mapping with a mutable outcome).

    Returns:
        The computed hex digest.
    """
    digest = hash_payload(evidence_payload(record))
    if isinstance(record, dict):
        outcome = dict(record.get("outcome") or {})
        outcome[HASH_KEY] = digest
        record["outcome"] = outcome
    else:
        outcome = dict(getattr(record, "outcome", None) or {})
        outcome[HASH_KEY] = digest
        record.outcome = outcome
    return digest


def verify_evidence_hash(record: Any) -> Optional[bool]:
    """Verify a record's stored hash against its current content.

    Args:
        record: EvidenceRecord or mapping.

    Returns:
        True/False when a hash is stored, None when none is stored
        (legacy record — unverifiable, not invalid).
    """
    outcome = (
        record.get("outcome") if isinstance(record, Mapping)
        else getattr(record, "outcome", None)
    ) or {}
    stored = outcome.get(HASH_KEY)
    if not stored:
        return None
    return stored == hash_payload(evidence_payload(record))


def build_archive_manifest(records: Sequence[Any]) -> Dict[str, Any]:
    """Build a hash manifest over a set of evidence records.

    Args:
        records: EvidenceRecord-like objects/mappings.

    Returns:
        ``{count, entries: [{id, title, sha256}], manifest_sha256}``
        where the manifest hash covers the sorted entry hashes, so
        adding/removing/altering any record changes it.
    """
    entries = []
    for record in records:
        rid = record.get("id") if isinstance(record, Mapping) else getattr(record, "id", None)
        title = record.get("title") if isinstance(record, Mapping) else getattr(record, "title", None)
        entries.append({
            "id": str(rid) if rid else None,
            "title": title,
            "sha256": hash_payload(evidence_payload(record)),
        })
    entries.sort(key=lambda e: (e["id"] or "", e["sha256"]))
    return {
        "count": len(entries),
        "entries": entries,
        "manifest_sha256": hash_payload([e["sha256"] for e in entries]),
    }


def build_evidence_archive(records: Sequence[Any]) -> bytes:
    """Build a ZIP archive: manifest.json + one JSON file per record.

    Args:
        records: EvidenceRecord-like objects/mappings.

    Returns:
        ZIP bytes. Deterministic entry order (sorted by id).
    """
    manifest = build_archive_manifest(records)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", canonical_json(manifest))
        payloads = sorted(
            (evidence_payload(r) for r in records),
            key=lambda p: hash_payload(p),
        )
        for index, payload in enumerate(payloads):
            archive.writestr(
                f"evidence/{index:04d}-{hash_payload(payload)[:12]}.json",
                canonical_json(payload),
            )
    return buffer.getvalue()
