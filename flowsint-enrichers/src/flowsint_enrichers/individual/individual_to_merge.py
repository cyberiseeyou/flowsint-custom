"""Flowsint enricher: entity resolution — merge duplicate Individuals.

Input: an Individual node. Output: the canonical Individual node(s)
after resolving duplicates in the sketch.

Calls the host API bridge (/trigger-merge), which runs the
entity-resolution pipeline (entity_resolution.py). Policy (tightened
2026-12-01 after external review): auto-merge ONLY same full name +
same birth month/year + an independent corroborating identifier
(shared phone/email/address), and never when either side is a
non-subject related person. Everything else becomes a structured
merge proposal (matching/conflicting identifiers, confidence,
explanation) flagged for investigator approval. Conflicting birth
month/year means distinct people. Duplicates are NEVER deleted —
they are annotated merged_into and linked to the canonical node with
a MERGED_INTO edge. Merge application is staged: a partial failure
is reported as partial_failure with the failed operations listed,
never as success.
"""

import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Individual

from flowsint_enrichers.osint_common import host_api_post
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.registry import flowsint_enricher


def _norm_name(name: str) -> str:
    """Normalize a name for matching (lowercase, strip punctuation)."""
    if not name:
        return ""
    name = name.lower()
    if "," in name:
        parts = [p.strip() for p in name.split(",", 1)]
        if len(parts) == 2 and parts[1]:
            name = f"{parts[1]} {parts[0]}"
    tokens = [t for t in re.split(r"\s+", name) if t not in ("jr", "sr", "ii", "iii", "iv")]
    name = " ".join(tokens)
    return re.sub(r"[^\w\s'\-]", " ", name).strip()


def _node_props(node: Any) -> Dict[str, Any]:
    """Extract flat properties from a GraphNode object."""
    raw = getattr(node, "nodeProperties", None) or {}
    props: Dict[str, Any] = {}
    if isinstance(raw, dict):
        for key, val in raw.items():
            short = key.split(".", 1)[-1] if "." in key else key
            props[short] = val
    props["element_id"] = getattr(node, "id", "") or ""
    return props



def _resolve_sketch_owner_identity(
    sketch_id: Optional[str],
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Resolve merge caller identity from the sketch owner in DB.

    The hardened host API requires the caller's own Flowsint JWT
    in ``X-Flowsint-Token`` and rejects ``requester_email``-only
    calls. This enricher runs in Celery with no request user, so
    identity comes from the sketch's owner profile loaded from
    Postgres -- never from enricher params or node data.

    Fail-closed: missing/invalid sketch, no owner, owner without
    email, unmintable token, or audit failure all return an
    error and the caller must not call the host. Successful
    resolution writes an AuditEvent naming the owner as actor.

    Args:
        sketch_id: Sketch UUID string for this enricher run.

    Returns:
        ``({profile_id, email, headers}, None)`` on success, or
        ``(None, error)`` when identity cannot be established.
    """
    if not sketch_id:
        return None, "merge caller identity: no sketch_id"
    try:
        from uuid import UUID

        from flowsint_core.core.enums import AuditActorType
        from flowsint_core.core.host_merge_auth import host_merge_headers
        from flowsint_core.core.models import Profile, Sketch
        from flowsint_core.core.postgre_db import SessionLocal
        from flowsint_core.core.services.audit_service import (
            create_audit_service,
        )

        sketch_uuid = UUID(str(sketch_id))
    except Exception as exc:  # noqa: BLE001 - fail closed below
        return None, f"merge caller identity unavailable: {exc}"
    db = SessionLocal()
    try:
        sketch = db.query(Sketch).filter(Sketch.id == sketch_uuid).first()
        if sketch is None:
            return None, "merge caller identity: sketch not found"
        if sketch.owner_id is None:
            return None, "merge caller identity: sketch has no owner"
        profile = (
            db.query(Profile).filter(Profile.id == sketch.owner_id).first()
        )
        if profile is None or not str(profile.email or "").strip():
            return None, "merge caller identity: owner profile/email missing"
        headers = host_merge_headers(profile)
        if not headers.get("X-Flowsint-Token"):
            return None, (
                "merge caller identity: could not mint host merge "
                "token (AUTH_SECRET unset in Celery?)"
            )
        # Audit before the host call; if the audit write fails we
        # do not proceed unaudited.
        create_audit_service(db).record(
            action="merge_enricher_caller_identity",
            actor_type=AuditActorType.SYSTEM,
            actor_id=profile.id,
            sketch_id=sketch.id,
            investigation_id=sketch.investigation_id,
            target_type="sketch",
            target_id=str(sketch.id),
            details={
                "source": "sketch_owner_db_lookup",
                "enricher": "individual_to_merge",
                "owner_email": profile.email,
            },
        )
        return {
            "profile_id": str(profile.id),
            "email": profile.email,
            "headers": headers,
        }, None
    except Exception as exc:  # noqa: BLE001 - fail closed
        db.rollback()
        return None, f"merge caller identity failed: {exc}"
    finally:
        db.close()

@flowsint_enricher
class IndividualToMergeEnricher(Enricher):
    """[Merge] Resolve duplicate Individual nodes in the sketch."""

    InputType = Individual
    OutputType = Individual

    def __init__(
        self,
        sketch_id: Optional[str] = None,
        scan_id: Optional[str] = None,
        vault=None,
        params: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            sketch_id=sketch_id,
            scan_id=scan_id,
            params_schema=self.get_params_schema(),
            vault=vault,
            params=params,
        )

    @classmethod
    def required_params(cls) -> bool:
        return False

    @classmethod
    def get_params_schema(cls) -> List[Dict[str, Any]]:
        return []

    @classmethod
    def name(cls) -> str:
        return "individual_to_merge"

    @classmethod
    def category(cls) -> str:
        return "Individual"

    @classmethod
    def key(cls) -> str:
        return "full_name"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            try:
                assert_enrichment_allowed(item)
            except ValueError as exc:
                Logger.error(self.sketch_id, {"message": str(exc)})
                continue

            if isinstance(item, str):
                cleaned.append(Individual.from_string(item.strip()))
            elif isinstance(item, dict) and item.get("full_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, Individual):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[Merge] The input type did not match."},
            )
        return cleaned

    def _find_anchor_id(self, ind: Individual) -> Optional[str]:
        """Find the input Individual's graph element id.

        Matches the sketch graph's Individual nodes by normalized full
        name plus any identifying property (birth_date, age, phone,
        email, residence). Returns None when no unique match exists —
        the host API then resolves all Individual pairs in the sketch.
        """
        if not self._graph_service:
            return None
        try:
            graph = self._graph_service.get_sketch_graph()
        except Exception:
            return None
        target_name = _norm_name(
            ind.full_name or f"{ind.first_name or ''} {ind.last_name or ''}"
        )
        target_birth = (ind.birth_date or "").strip()
        target_age = ind.age
        candidates = []
        for node in graph.nodes:
            ntype = (getattr(node, "nodeType", "") or "").lower()
            if "individual" not in ntype:
                continue
            props = _node_props(node)
            if props.get("merged_into") or props.get("status") == "merged":
                continue
            name = _norm_name(props.get("full_name") or "")
            if not name or name != target_name:
                continue
            score = 0
            if target_birth and props.get("birth_date") == target_birth:
                score += 3
            if target_age is not None and props.get("age") == target_age:
                score += 2
            if props.get("place_of_residence") and ind.place_of_residence:
                if str(props["place_of_residence"]).lower() in str(ind.place_of_residence).lower():
                    score += 1
            candidates.append((score, props["element_id"]))
        if not candidates:
            return None
        candidates.sort(reverse=True)
        # Unique best match, or a clear winner over the rest.
        if len(candidates) == 1 or candidates[0][0] > candidates[1][0]:
            return candidates[0][1]
        return None

    def _run_on_host(
        self, sketch_id: str, node_id: Optional[str]
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Call the host API merge endpoint for this sketch.

        Returns:
            (outcome, error): the resolution outcome on success,
            or (None, error text) when the host could not run —
            the caller must surface that as an incomplete job,
            never a silent success.
        """
        identity, identity_error = _resolve_sketch_owner_identity(sketch_id)
        if identity_error or identity is None:
            # Fail closed: never call the host without a verified
            # sketch-owner identity (new host would 401 anyway,
            # and an unauthenticated merge must not be attempted).
            error = identity_error or "merge caller identity missing"
            Logger.error(
                self.sketch_id, {"message": f"[Merge] {error}"}
            )
            return None, error
        Logger.info(
            self.sketch_id,
            {"message": f"[Merge] Resolving duplicates in sketch {sketch_id}..."},
        )
        # Wait out host rate limiting (token bucket burst 30,
        # refill 120/min) instead of failing the merge check:
        # concurrent resolve-all / post-enrichment checks share
        # the bucket. Retry-After from the host wins when sent.
        status, data = 0, {}
        for attempt in range(8):
            status, data = host_api_post(
                "/trigger-merge",
                {
                    "sketch_id": sketch_id,
                    "node_id": node_id,
                    "use_llm": True,
                    # Legacy field for the old host during the swap
                    # window; new host ignores it and uses the JWT.
                    "requester_email": identity["email"],
                },
                timeout=600,
                headers=identity["headers"],
            )
            if status != 429 or attempt == 7:
                break
            try:
                wait = float(data.get("retry_after_seconds"))
            except (TypeError, ValueError):
                wait = float(2 ** attempt)
            time.sleep(min(wait + 0.1, 30.0))
        if status == 200:
            if data.get("status") == "error":
                error = str(data.get("error") or "host merge error")
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Merge] API returned error: {error}"},
                )
                return None, error
            return data, None
        error = f"host API status {status}: {data.get('error', '')}"
        Logger.error(
            self.sketch_id,
            {"message": f"[Merge] API request failed: {error}"},
        )
        return None, error

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Resolve duplicates for the input Individual(s)."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        errors: List[str] = []

        seen_anchors: set = set()
        for ind in data:
            anchor_id = self._find_anchor_id(ind)
            if anchor_id and anchor_id in seen_anchors:
                continue
            if anchor_id:
                seen_anchors.add(anchor_id)
            outcome, error = self._run_on_host(self.sketch_id, anchor_id)
            if error:
                errors.append(error)
                continue
            if not outcome:
                continue
            self._extracted_data.append(outcome)
            # Return the canonical Individuals so the framework records
            # the merge result.
            for m in outcome.get("merges", []):
                props = m.get("merged_props") or {}
                name = props.get("full_name") or ind.full_name or ""
                enriched.append(Individual(
                    full_name=name,
                    first_name=props.get("first_name") or ind.first_name,
                    middle_name=props.get("middle_name") or ind.middle_name,
                    last_name=props.get("last_name") or ind.last_name,
                    birth_date=props.get("birth_date") or ind.birth_date,
                    age=props.get("age") if props.get("age") is not None else ind.age,
                    aliases=props.get("aliases"),
                    collected_at=datetime.now(timezone.utc).isoformat(),
                ))

        if errors:
            # A failed host run means duplicates were NOT checked;
            # report incomplete instead of a silent success.
            self._job_outcome = {
                "status": "incomplete",
                "reason": (
                    "merge resolution did not run: "
                    + "; ".join(errors)
                ),
                "suggested_prerequisites": [],
                "sources_checked": [],
                "sources_unchecked": ["entity_resolution"],
            }
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Log the merge outcome (the host API already wrote the graph)."""
        for outcome in getattr(self, "_extracted_data", []):
            merges = outcome.get("merges", [])
            flagged = outcome.get("flagged", [])
            partial = outcome.get("partial_failures", [])
            Logger.info(
                self.sketch_id,
                {"message": (
                    f"[Merge] {len(merges)} merge(s), "
                    f"{len(flagged)} proposal(s) flagged for review, "
                    f"{len(partial)} partial failure(s), "
                    f"{outcome.get('reviewed', 0)} pair(s) reviewed."
                )},
            )
            for m in merges:
                Logger.info(
                    self.sketch_id,
                    {"message": (
                        f"[Merge] {m.get('duplicate_id')} merged into "
                        f"{m.get('canonical_id')} "
                        f"({m.get('verdict')}, conf {m.get('confidence')})."
                    )},
                )
            for p in partial:
                Logger.error(
                    self.sketch_id,
                    {"message": (
                        f"[Merge] PARTIAL FAILURE merging "
                        f"{p.get('duplicate_id')} into {p.get('canonical_id')}: "
                        f"failed ops {p.get('failed_operations')}. "
                        "Re-run the merge to complete the remaining operations."
                    )},
                )
        return results
