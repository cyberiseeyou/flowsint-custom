"""
Graph service for high-level graph operations.

This module provides a service layer for graph operations,
integrating repository and logging functionality.
"""

from contextvars import ContextVar
from typing import Any, Dict, List, Optional, Protocol

from flowsint_types import FlowsintType
from pydantic import BaseModel

from .repository import Neo4jGraphRepository
from .repository_protocol import GraphRepositoryProtocol
from .serializer import GraphSerializer, TypeResolver
from .types import GraphData, GraphDict, GraphNode

# Observation source for graph writes in the current execution
# context. The chat executor sets this to "ai_assistant" so AI-made
# writes are attributed to the assistant, not the investigator.
observation_source_context: ContextVar[str] = ContextVar(
    "observation_source_context", default="investigator"
)


class LoggerProtocol(Protocol):
    """Protocol for logger implementations."""

    @staticmethod
    def graph_append(sketch_id: str, message: Dict[str, Any]) -> None:
        """Log a graph append message."""
        ...


class GraphService:
    """
    High-level service for graph operations.

    This service provides a clean interface for enricher operations,
    handling both graph persistence and logging with proper separation of concerns.

    This service can support FlowsintType input or GraphNode input.
    """

    def __init__(
        self,
        sketch_id: str,
        repository: GraphRepositoryProtocol,
        logger: Optional[LoggerProtocol] = None,
        enable_batching: bool = False,
        type_resolver: Optional[TypeResolver] = None,
    ):
        """
        Initialize the graph service.

        Args:
            sketch_id: Investigation sketch ID
            repository: Repository instance (required - dependency injection)
            logger: Optional logger instance
            enable_batching: Enable batch operations
            type_resolver: Optional callable to resolve custom types by name

        Raises:
            ValueError: If repository is not provided
        """
        if repository is None:
            raise ValueError(
                "repository is required. Use create_graph_service() factory "
                "or provide a GraphRepositoryProtocol implementation."
            )
        self._sketch_id = sketch_id
        self._repository = repository
        self._logger = logger
        self._enable_batching = enable_batching
        self._type_resolver = type_resolver
        # Source label recorded on observations for writes through this
        # service instance ("investigator" for UI/API, "ai_assistant"
        # for chat). Enricher runs record via the Celery task diff.
        self.observation_source = "investigator"
        self.record_observations = True
        # Track K: person writes made through this instance, so the
        # variant-duplicate guard sees subjects created earlier in
        # the same (possibly batched) unit of work.
        self._pending_person_writes: List[Dict[str, Any]] = []

    def _effective_observation_source(self) -> str:
        if self.observation_source != "investigator":
            return self.observation_source
        return observation_source_context.get()

    # Identity fields an enricher write may never overwrite on an
    # investigator-seeded node. The investigator's stated identity
    # is authoritative; conflicting enricher values are recorded
    # as observations + a seed_conflicts entry instead (Farrah E
    # overwrite of the Farrah L seed node, 2026-12-02).
    _SEED_IDENTITY_FIELDS = (
        "full_name",
        "first_name",
        "middle_name",
        "last_name",
        "birth_date",
        "place_of_residence",
    )
    _SEED_IDENTITY_PREFIXES = ("current_address",)


    def _normalize_person_names(
        self,
        neo4j_dict: Dict[str, Any],
        entity: Optional[Any] = None,
    ) -> None:
        """Repair defective person name fields before a graph write.

        Entity-creation boundary (defense in depth): a surname
        carrying a glued middle initial (``last_name="L
        Johnson"``) is split into middle_initial + surname,
        the full name rebuilt, and the original form preserved
        as an alias with a ``name_repair`` note — no matter
        which parser produced the fields. When the node label
        equals the defective full name, the label follows the
        repair (labels are the dedupe key; a defective label
        forks duplicates). Best-effort: failures leave the
        write unchanged.
        """
        try:
            node_type = str(neo4j_dict.get("nodeType") or "").lower()
            base_type = str(
                neo4j_dict.get("nodeProperties.custom_base_type") or ""
            ).lower()
            if node_type != "individual" and base_type != "individual":
                return
            from flowsint_core.core.services import name_normalization as _nn

            props = {
                key: neo4j_dict.get(f"nodeProperties.{key}")
                for key in (
                    "full_name", "first_name", "middle_name",
                    "middle_initial", "last_name", "name_suffix",
                    "aliases", "name_repair",
                )
            }
            if not (props.get("last_name") or props.get("full_name")):
                return
            repaired, repairs = _nn.normalize_person_name_fields(props)
            if not repairs:
                return
            for key in (
                "full_name", "first_name", "middle_name",
                "middle_initial", "last_name", "name_suffix",
                "aliases", "name_repair",
            ):
                if key in repaired:
                    neo4j_dict[f"nodeProperties.{key}"] = repaired[key]
                    if entity is not None and hasattr(entity, key):
                        try:
                            setattr(entity, key, repaired[key])
                        except Exception:
                            pass
            old_full = str(props.get("full_name") or "")
            new_full = str(repaired.get("full_name") or "")
            if (
                new_full
                and old_full
                and new_full != old_full
                and str(neo4j_dict.get("nodeLabel") or "") == old_full
            ):
                neo4j_dict["nodeLabel"] = new_full
        except Exception:
            return


    def _ensure_document_content(
        self, neo4j_dict: Dict[str, Any]
    ) -> None:
        """Fill readable ``content`` on Document nodes.

        A Document node without rendered content is a stub
        the investigator cannot read; render its description
        payload (JSON or text) into Markdown at the write
        boundary so every writer produces a real document.
        Best-effort: failures leave the write unchanged.
        """
        try:
            node_type = str(neo4j_dict.get("nodeType") or "").lower()
            if node_type != "document":
                return
            if str(
                neo4j_dict.get("nodeProperties.content") or ""
            ).strip():
                return
            description = neo4j_dict.get(
                "nodeProperties.description"
            )
            if not str(description or "").strip():
                return
            from flowsint_core.core.services.document_render import (
                render_document_markdown,
            )

            title = str(
                neo4j_dict.get("nodeProperties.title")
                or neo4j_dict.get("nodeLabel")
                or "Document"
            )
            neo4j_dict["nodeProperties.content"] = (
                render_document_markdown(title, description)
            )
            neo4j_dict["nodeProperties.content_format"] = "markdown"
        except Exception:
            return

    def _normalize_person_name_updates(
        self, flatten_updates: Dict[str, Any]
    ) -> None:
        """Repair name fields inside a flattened node update.

        Only updates touching person name fields are examined;
        the repair runs on the update's own name props (a
        partial update carrying only ``last_name="L Johnson"``
        still splits correctly). Best-effort.
        """
        try:
            name_keys = (
                "full_name", "first_name", "middle_name",
                "middle_initial", "last_name", "name_suffix",
                "aliases", "name_repair",
            )
            props = {
                key: flatten_updates.get(f"nodeProperties.{key}")
                for key in name_keys
                if f"nodeProperties.{key}" in flatten_updates
            }
            if not (props.get("last_name") or props.get("full_name")):
                return
            from flowsint_core.core.services import name_normalization as _nn

            repaired, repairs = _nn.normalize_person_name_fields(props)
            if not repairs:
                return
            for key in name_keys:
                if key in repaired:
                    flatten_updates[f"nodeProperties.{key}"] = repaired[key]
        except Exception:
            return

    def _protect_seed_identity(
        self,
        neo4j_dict: Dict[str, Any],
        entity: Optional[Any] = None,
    ) -> None:
        """Restore investigator-seeded identity fields before a write.

        When the node being written already exists with
        ``investigator_seed`` provenance and the incoming write is
        not itself investigator-seeded, identity fields keep their
        seed values. Conflicting incoming values are preserved as
        observations (so contradiction review surfaces them) and
        appended to the node's ``seed_conflicts`` JSON prop.
        Best-effort: any failure leaves the write unchanged.
        """
        import json as _json
        from datetime import datetime, timezone

        try:
            node_type = neo4j_dict.get("nodeType")
            node_label = neo4j_dict.get("nodeLabel")
            if not node_type or not node_label:
                return
            lookup = getattr(
                self._repository, "get_node_by_type_label", None
            )
            if lookup is None:
                return
            existing = lookup(node_type, node_label, self._sketch_id)
            if not existing:
                return

            def _sources_of(props: Dict[str, Any]) -> List[str]:
                out: List[str] = []
                raw = props.get("nodeProperties.sources")
                if isinstance(raw, (list, tuple)):
                    out.extend(str(s) for s in raw if s)
                single = props.get("nodeProperties.source")
                if single:
                    out.append(str(single))
                return out

            existing_sources = _sources_of(existing)
            if "investigator_seed" not in existing_sources:
                return
            incoming_source = str(
                neo4j_dict.get("nodeProperties.source") or ""
            )
            if incoming_source == "investigator_seed":
                return

            now = datetime.now(timezone.utc).isoformat()
            conflicts: List[Dict[str, Any]] = []
            for field in self._SEED_IDENTITY_FIELDS:
                key = f"nodeProperties.{field}"
                seed_value = existing.get(key)
                incoming_value = neo4j_dict.get(key)
                if seed_value in (None, "") or incoming_value in (None, ""):
                    continue
                if str(seed_value) == str(incoming_value):
                    continue
                neo4j_dict[key] = seed_value
                conflicts.append({
                    "field": field,
                    "seed_value": str(seed_value),
                    "incoming_value": str(incoming_value),
                    "source": incoming_source or "unknown",
                    "at": now,
                })
                if entity is not None and hasattr(entity, field):
                    try:
                        setattr(entity, field, seed_value)
                    except Exception:
                        pass
            for prefix in self._SEED_IDENTITY_PREFIXES:
                flat_prefix = f"nodeProperties.{prefix}"
                seed_group = {
                    k: v for k, v in existing.items()
                    if k == flat_prefix or k.startswith(flat_prefix + ".")
                }
                incoming_group = {
                    k: v for k, v in neo4j_dict.items()
                    if k == flat_prefix or k.startswith(flat_prefix + ".")
                }
                if not seed_group or not incoming_group:
                    continue
                if seed_group == incoming_group:
                    continue
                for key in list(neo4j_dict.keys()):
                    if key == flat_prefix or key.startswith(flat_prefix + "."):
                        del neo4j_dict[key]
                neo4j_dict.update(seed_group)
                conflicts.append({
                    "field": prefix,
                    "seed_value": _json.dumps(seed_group, default=str)[:500],
                    "incoming_value": _json.dumps(
                        incoming_group, default=str
                    )[:500],
                    "source": incoming_source or "unknown",
                    "at": now,
                })

            # Provenance union: a write must never drop the
            # investigator_seed marker from sources.
            merged_sources = sorted(
                set(existing_sources) | set(_sources_of(neo4j_dict))
            )
            if merged_sources:
                neo4j_dict["nodeProperties.sources"] = merged_sources
                if entity is not None and hasattr(entity, "sources"):
                    try:
                        entity.sources = merged_sources
                    except Exception:
                        pass

            # Surname-variant union (Track J): enrichers may ADD
            # variants with provenance, but a seeded variant is
            # never dropped by a write that omits it.
            self._union_seed_variants(existing, neo4j_dict, entity)

            if not conflicts:
                return
            prior_conflicts: List[Dict[str, Any]] = []
            raw_prior = existing.get("nodeProperties.seed_conflicts")
            if isinstance(raw_prior, str) and raw_prior.strip():
                try:
                    parsed = _json.loads(raw_prior)
                    if isinstance(parsed, list):
                        prior_conflicts = [
                            c for c in parsed if isinstance(c, dict)
                        ]
                except ValueError:
                    prior_conflicts = []
            neo4j_dict["nodeProperties.seed_conflicts"] = _json.dumps(
                (prior_conflicts + conflicts)[-50:], default=str
            )
            node_uuid = existing.get("uuid")
            if node_uuid and self.record_observations:
                try:
                    from flowsint_core.core.services.observation_service import (
                        record_node_write_observations,
                    )

                    observation_props: Dict[str, Any] = {
                        c["field"]: c["incoming_value"] for c in conflicts
                    }
                    observation_props["source"] = (
                        incoming_source
                        or self._effective_observation_source()
                    )
                    observation_props["collected_at"] = now
                    record_node_write_observations(
                        self._sketch_id,
                        str(node_uuid),
                        observation_props,
                        default_source=observation_props["source"],
                    )
                except Exception:
                    pass
        except Exception:
            # Seed protection is best-effort provenance safety; it
            # must never fail the graph write itself.
            return

    @staticmethod
    def _union_seed_variants(
        existing: Dict[str, Any],
        neo4j_dict: Dict[str, Any],
        entity: Optional[Any] = None,
    ) -> None:
        """Union surname-variant props on a seeded node write.

        Existing variants come from the stored ``name_variants``
        prop and ``seed_anchors`` JSON; incoming variants (added
        by an enricher with provenance) merge in, winning per
        surname. ``alternate_surnames`` is rebuilt from the
        union. No-op when neither side carries variants.
        """
        import json as _json
        import re as _re

        def _entries(raw: Any) -> List[Dict[str, Any]]:
            if isinstance(raw, str):
                try:
                    raw = _json.loads(raw)
                except ValueError:
                    return []
            if not isinstance(raw, list):
                return []
            return [e for e in raw if isinstance(e, dict)]

        def _key(entry: Dict[str, Any]) -> str:
            key = str(entry.get("surname_key") or "")
            if key:
                return key
            tokens = _re.findall(
                r"[a-z]+", str(entry.get("surname") or "").lower()
            )
            return tokens[-1] if tokens else ""

        existing_entries = _entries(
            existing.get("nodeProperties.name_variants")
        )
        stored = existing.get("nodeProperties.seed_anchors")
        if isinstance(stored, str):
            try:
                stored = _json.loads(stored)
            except ValueError:
                stored = {}
        if isinstance(stored, dict):
            existing_entries.extend(_entries(stored.get("name_variants")))
        incoming_entries = _entries(
            neo4j_dict.get("nodeProperties.name_variants")
        )
        if not existing_entries and not incoming_entries:
            return
        by_key: Dict[str, Dict[str, Any]] = {}
        for entry in existing_entries:
            key = _key(entry)
            if key:
                by_key[key] = entry
        for entry in incoming_entries:
            key = _key(entry)
            if key:
                by_key[key] = entry
        union = [by_key[key] for key in sorted(by_key)]
        neo4j_dict["nodeProperties.name_variants"] = _json.dumps(union)
        surnames = [
            str(e.get("surname") or "") for e in union if e.get("surname")
        ]
        neo4j_dict["nodeProperties.alternate_surnames"] = surnames
        if entity is not None:
            for attr, value in (
                ("name_variants", _json.dumps(union)),
                ("alternate_surnames", surnames),
            ):
                if hasattr(entity, attr):
                    try:
                        setattr(entity, attr, value)
                    except Exception:
                        pass

    _SOURCE_URL_FLAT_KEYS = (
        "source_url", "source_urls", "source_url_by_enricher",
        "source_url_suspect", "source_url_suspect_url",
        "source_url_suspect_reason", "source_url_suspect_at",
    )

    def _union_source_urls(
        self,
        neo4j_dict: Dict[str, Any],
        entity: Optional[Any] = None,
    ) -> None:
        """Union source-record URLs with the stored node's, pre-write.

        Node writes MERGE by (type, label) with ``SET n += $props``,
        so an incoming ``source_urls`` list would replace the
        stored one and drop record URLs earlier enrichers
        attached. Union them here (lists merge, by-enricher maps
        merge, suspect flags survive) so URL provenance only
        ever grows. Best-effort: any failure leaves the write
        unchanged.
        """
        try:
            from flowsint_core.core.source_url import union_source_url_props

            node_type = neo4j_dict.get("nodeType")
            node_label = neo4j_dict.get("nodeLabel")
            if not node_type or not node_label:
                return
            lookup = getattr(
                self._repository, "get_node_by_type_label", None
            )
            if lookup is None:
                return
            existing = lookup(node_type, node_label, self._sketch_id)
            if not existing:
                return

            def _props_of(flat: Dict[str, Any]) -> Dict[str, Any]:
                return {
                    key: flat.get(f"nodeProperties.{key}")
                    for key in self._SOURCE_URL_FLAT_KEYS
                }

            merged = union_source_url_props(
                _props_of(existing), _props_of(neo4j_dict)
            )
            for key, value in merged.items():
                neo4j_dict[f"nodeProperties.{key}"] = value
                if entity is not None and hasattr(entity, key):
                    try:
                        setattr(entity, key, value)
                    except Exception:
                        pass
        except Exception:
            # URL union is provenance safety; it must never fail
            # the graph write itself.
            return

    # --- Track K: variant-duplicate guard + maiden derivation ---

    _MAIDEN_PROP_KEYS = (
        "maiden_name", "maiden_surname", "birth_surname", "nee",
        "married_name", "married_surname", "current_surname",
    )

    def _bare_props(self, neo4j_dict: Dict[str, Any]) -> Dict[str, Any]:
        """Bare node properties from a flattened neo4j dict.

        Dot-flattened nested props (``nodeProperties.seed_anchors
        .name_variants``) are reconstructed into nested dicts so
        variant detection sees the same shape as a graph read.
        """
        props: Dict[str, Any] = {}
        for key, value in neo4j_dict.items():
            if not key.startswith("nodeProperties."):
                continue
            rest = key[len("nodeProperties."):]
            if "." not in rest:
                props[rest] = value
                continue
            head, tail = rest.split(".", 1)
            nested = props.get(head)
            if not isinstance(nested, dict):
                nested = {}
                props[head] = nested
            nested[tail] = value
        return props

    def _is_person_dict(self, neo4j_dict: Dict[str, Any]) -> bool:
        """True when a flattened dict is an Individual(-derived) node."""
        node_type = str(neo4j_dict.get("nodeType") or "").lower()
        base_type = str(
            neo4j_dict.get("nodeProperties.custom_base_type") or ""
        ).lower()
        return node_type == "individual" or base_type == "individual"

    def _authorized_subject_entries(self) -> List[Dict[str, Any]]:
        """Person entries for variant-duplicate detection.

        Loads the sketch graph and returns every person node as
        ``{node_id, uuid, label, props}`` (detection filters to
        authorized subjects), plus person writes pending through
        this instance (batched creates not yet flushed).
        """
        entries: List[Dict[str, Any]] = []
        try:
            from .types import node_props_dict

            graph = self.get_sketch_graph()
            for node in graph.nodes:
                props = node_props_dict(node)
                node_type = str(getattr(node, "nodeType", "") or "").lower()
                base_type = str(props.get("custom_base_type") or "").lower()
                if node_type != "individual" and base_type != "individual":
                    continue
                entries.append({
                    "node_id": str(node.id or ""),
                    "uuid": str(node.uuid or ""),
                    "label": str(
                        props.get("full_name") or node.nodeLabel or ""
                    ),
                    "props": props,
                })
        except Exception:
            pass
        entries.extend(self._pending_person_writes)
        return entries

    def _stamp_variant_suspect(
        self, neo4j_dict: Dict[str, Any], verdict: Dict[str, Any]
    ) -> None:
        """Stamp variant-suspect review markers onto a node write."""
        neo4j_dict["nodeProperties.variant_suspect_of"] = (
            verdict.get("subject_uuid") or verdict.get("subject_node_id") or ""
        )
        neo4j_dict["nodeProperties.variant_suspect_reason"] = (
            verdict.get("redirect") or ""
        )
        neo4j_dict["nodeProperties.needs_review"] = True
        neo4j_dict["nodeProperties.review_reason"] = (
            verdict.get("redirect") or ""
        )
        # A variant-suspect is a candidate pending review: if
        # the write carries no role, default it to
        # candidate_subject (never an authorized role).
        if not neo4j_dict.get("nodeProperties.investigation_role"):
            neo4j_dict["nodeProperties.investigation_role"] = (
                "candidate_subject"
            )
            neo4j_dict.setdefault(
                "nodeProperties.enrichment_allowed", False
            )

    def _guard_variant_duplicate(
        self, neo4j_dict: Dict[str, Any], *, enricher_path: bool
    ) -> None:
        """Refuse/stamp variant duplicates at person creation (K2).

        A new Individual that is a surname-variant duplicate of
        an authorized subject (see services/variant_duplicate)
        is refused on investigator paths (API/UI/chat funnel
        through ``create_node``) with a structured redirect to
        add_name_variant/merge. The softer possible-variant
        case is refused with a propose-variant response unless
        the write carries ``distinct_person_evidence``, in
        which case the node is created as a candidate stamped
        ``variant_suspect_of`` for review. Enricher writes
        (``create_node_from_flowsint_type``) never fail the job:
        suspected duplicates are stamped and proceed as
        candidates; post-enrichment review surfaces the merge
        candidate. Writes to an existing node (same type+label)
        are updates, not creations, and are never guarded —
        investigator repairs through nodes/edit stay possible.

        Raises:
            ValidationError: On investigator paths when the
                creation is a variant duplicate without
                distinct-person evidence.
        """
        if not self._is_person_dict(neo4j_dict):
            return
        node_type = neo4j_dict.get("nodeType")
        node_label = neo4j_dict.get("nodeLabel")
        lookup = getattr(self._repository, "get_node_by_type_label", None)
        if lookup is not None and node_type and node_label:
            try:
                if lookup(node_type, node_label, self._sketch_id):
                    return  # existing node: update, not creation
            except Exception:
                pass
        if node_label and any(
            pending.get("label") == node_label
            for pending in self._pending_person_writes
        ):
            return
        props = self._bare_props(neo4j_dict)
        try:
            from flowsint_core.core.services.variant_duplicate import (
                VERDICT_HARD,
                detect_variant_duplicate,
                distinct_person_evidence_of,
            )

            verdict = detect_variant_duplicate(
                props, self._authorized_subject_entries()
            )
        except Exception:
            # Detection is layered defense (chat pre-check, gate
            # K3, merge candidates); an internal detection error
            # must not break unrelated person creation.
            return
        if verdict is None:
            return
        if enricher_path:
            self._stamp_variant_suspect(neo4j_dict, verdict)
            return
        evidence = distinct_person_evidence_of(props)
        if verdict["verdict"] != VERDICT_HARD and evidence:
            self._stamp_variant_suspect(neo4j_dict, verdict)
            return
        from flowsint_core.core.services.exceptions import ValidationError

        raise ValidationError(
            f"{verdict['redirect']}. {verdict['guidance']}"
        )

    def _track_pending_person_write(self, neo4j_dict: Dict[str, Any]) -> None:
        """Remember a person write for later guard checks."""
        if not self._is_person_dict(neo4j_dict):
            return
        props = self._bare_props(neo4j_dict)
        self._pending_person_writes.append({
            "node_id": "",
            "uuid": str(props.get("uuid") or ""),
            "label": str(
                props.get("full_name") or neo4j_dict.get("nodeLabel") or ""
            ),
            "props": props,
        })

    def _derive_maiden_variants_flat(
        self,
        neo4j_dict: Dict[str, Any],
        entity: Optional[Any] = None,
    ) -> None:
        """Derive maiden-name variants on a person write (K5).

        Enricher write-back and investigator creates carrying
        ``maiden_name`` (or a recorded married surname) derive
        that surname as a variant with provenance
        ``maiden_name_record``, written consistently to
        name_variants / alternate_surnames / seed_anchors.
        Best-effort: failures leave the write unchanged.
        """
        if not self._is_person_dict(neo4j_dict):
            return
        props = self._bare_props(neo4j_dict)
        if not any(props.get(key) for key in self._MAIDEN_PROP_KEYS):
            return
        try:
            import json as _json

            from flowsint_core.core.services.name_variants import (
                apply_variants_to_props,
                derive_maiden_variants,
            )

            records = derive_maiden_variants(props)
            if not records:
                return
            updated, _added = apply_variants_to_props(props, records)
            neo4j_dict["nodeProperties.name_variants"] = _json.dumps(
                updated.get("name_variants") or []
            )
            neo4j_dict["nodeProperties.alternate_surnames"] = (
                updated.get("alternate_surnames") or []
            )
            neo4j_dict["nodeProperties.seed_anchors"] = _json.dumps(
                updated.get("seed_anchors") or {}
            )
            if updated.get("aliases"):
                neo4j_dict["nodeProperties.aliases"] = updated["aliases"]
            if entity is not None:
                for attr, value in (
                    ("name_variants", neo4j_dict["nodeProperties.name_variants"]),
                    ("alternate_surnames", updated.get("alternate_surnames") or []),
                    ("seed_anchors", neo4j_dict["nodeProperties.seed_anchors"]),
                ):
                    if hasattr(entity, attr):
                        try:
                            setattr(entity, attr, value)
                        except Exception:
                            pass
        except Exception:
            return

    def _derive_maiden_variants_update(
        self, element_id: str, flatten_updates: Dict[str, Any]
    ) -> None:
        """Derive maiden variants when an update sets maiden props.

        Reads the stored node, overlays the update, and folds
        derived variant surfaces into the same update (no
        recursive write). Best-effort.
        """
        if not any(
            f"nodeProperties.{key}" in flatten_updates
            for key in self._MAIDEN_PROP_KEYS
        ):
            return
        try:
            import json as _json

            from flowsint_core.core.services.name_variants import (
                apply_variants_to_props,
                derive_maiden_variants,
            )

            from .types import node_props_dict

            nodes = self.get_nodes_by_ids([element_id])
            if not nodes:
                return
            props = node_props_dict(nodes[0])
            for key, value in flatten_updates.items():
                if key.startswith("nodeProperties."):
                    props[key[len("nodeProperties."):]] = value
            records = derive_maiden_variants(props)
            if not records:
                return
            updated, _added = apply_variants_to_props(props, records)
            flatten_updates["nodeProperties.name_variants"] = _json.dumps(
                updated.get("name_variants") or []
            )
            flatten_updates["nodeProperties.alternate_surnames"] = (
                updated.get("alternate_surnames") or []
            )
            flatten_updates["nodeProperties.seed_anchors"] = _json.dumps(
                updated.get("seed_anchors") or {}
            )
            if updated.get("aliases"):
                flatten_updates["nodeProperties.aliases"] = updated["aliases"]
        except Exception:
            return

    def _after_node_write(self, element_id: Optional[str]) -> None:
        """Best-effort provenance recording after a non-batched write.

        Records observations for the node's data properties and syncs
        the primary-subject record when role properties are present.
        Never raises into the graph write path.
        """
        if not self.record_observations or not element_id:
            return
        try:
            rows = self._repository.get_nodes_by_ids([element_id], self._sketch_id)
            if not rows:
                return
            props = rows[0].get("data") or rows[0]
            node_uuid = props.get("uuid")
            if not node_uuid:
                return
            # Repository rows carry flattened storage keys
            # (nodeProperties.<name>); normalize to bare names. The
            # nested entity keys are authoritative: overlay them
            # after top-level duplicates so a stale top-level mirror
            # value can never win over the entity value.
            normalized: Dict[str, Any] = {}
            for k, v in props.items():
                if k.startswith("nodeMetadata."):
                    continue
                if not k.startswith("nodeProperties."):
                    normalized[k] = v
            for k, v in props.items():
                if k.startswith("nodeProperties."):
                    normalized[k[len("nodeProperties."):]] = v
            props = normalized
            from flowsint_core.core.services.observation_service import (
                record_node_write_observations,
            )

            record_node_write_observations(
                self._sketch_id, str(node_uuid), props,
                default_source=self._effective_observation_source(),
            )
            if "investigation_role" in props:
                self._sync_subject_record(str(node_uuid), props)
        except Exception:
            # Provenance recording must never fail a graph write.
            pass

    def _sync_subject_record(self, node_uuid: str, props: Dict[str, Any]) -> None:
        """Mirror role properties into the primary_subjects record."""
        from uuid import UUID as _UUID

        from flowsint_core.core.enums import InvestigationRole
        from flowsint_core.core.models import PrimarySubject
        from flowsint_core.core.postgre_db import SessionLocal
        from flowsint_core.core.repositories import (
            PrimarySubjectRepository,
            SketchRepository,
        )

        role_raw = str(props.get("investigation_role") or "").lower()
        try:
            role = InvestigationRole(role_raw)
        except ValueError:
            return
        allowed_raw = props.get("enrichment_allowed")
        allowed = allowed_raw is True or (
            isinstance(allowed_raw, str)
            and allowed_raw.strip().lower() in {"true", "1", "yes"}
        ) or allowed_raw == 1
        allowed = allowed and role in (
            InvestigationRole.PRIMARY_SUBJECT,
            InvestigationRole.FAMILY_MEMBER,
        )
        session = SessionLocal()
        try:
            sketch_id = _UUID(str(self._sketch_id))
            repo = PrimarySubjectRepository(session)
            record = repo.get_by_node(sketch_id, node_uuid)
            if record is None:
                sketch = SketchRepository(session).get_by_id(sketch_id)
                record = PrimarySubject(
                    investigation_id=sketch.investigation_id if sketch else None,
                    sketch_id=sketch_id,
                    node_uuid=node_uuid,
                    designated_via="graph_write",
                )
                repo.add(record)
            record.node_label = props.get("nodeLabel") or record.node_label
            record.role = role
            record.enrichment_allowed = allowed
            session.commit()
        finally:
            session.close()

    @property
    def sketch_id(self) -> str:
        """Get the sketch ID."""
        return self._sketch_id

    @property
    def repository(self) -> GraphRepositoryProtocol:
        """Get the underlying repository."""
        return self._repository

    def create_node(self, node_obj: GraphNode) -> str | None:
        """
        Create or update a node in the graph.

        Supports one signatures:
         - GraphNode object: create_node(obj)

        Args:
            node_obj: a GraphNode object
        """

        if isinstance(node_obj, FlowsintType):
            raise Exception(
                "create_node method takes a GraphNode as input. If you want to insert a node from a FlowsintType, please use create_node_from_flowsint_type method."
            )

        neo4j_node_dict: GraphDict = GraphSerializer.graph_node_to_neo4j_dict(node_obj)
        self._normalize_person_names(neo4j_node_dict)
        self._ensure_document_content(neo4j_node_dict)
        # Track K2: investigator-path creation of a variant
        # duplicate is refused with a redirect.
        self._guard_variant_duplicate(neo4j_node_dict, enricher_path=False)
        self._protect_seed_identity(neo4j_node_dict)
        self._derive_maiden_variants_flat(neo4j_node_dict)
        self._union_source_urls(neo4j_node_dict)
        self._track_pending_person_write(neo4j_node_dict)

        if self._enable_batching:
            self._repository.add_to_batch(
                "node",
                node_obj=neo4j_node_dict,
                sketch_id=self._sketch_id,
            )
        else:
            element_id = self._repository.create_node(
                node_obj=neo4j_node_dict,
                sketch_id=self._sketch_id,
            )
            self._after_node_write(element_id)
            return element_id

    def create_node_from_flowsint_type(self, node_obj: FlowsintType) -> str | None:
        """
        Create or update a node in the graph.

        Supports one signatures:
         - FlowsintType object: create_node(obj)

        Args:
            node_obj: a FlowsintType object
        """

        if isinstance(node_obj, GraphNode):
            raise Exception(
                "create_node_from_flowsint_type method takes a FlowsintType as input. If you want to insert a node from a GraphNode, please use create_node method."
            )

        neo4j_node_dict: GraphDict = GraphSerializer.flowsint_type_to_neo4j_dict(
            node_obj
        )
        self._normalize_person_names(neo4j_node_dict, entity=node_obj)
        self._ensure_document_content(neo4j_node_dict)
        # Track K2: enricher writes stamp suspected variant
        # duplicates for review instead of failing the job.
        self._guard_variant_duplicate(neo4j_node_dict, enricher_path=True)
        self._protect_seed_identity(neo4j_node_dict, entity=node_obj)
        self._derive_maiden_variants_flat(neo4j_node_dict, entity=node_obj)
        self._union_source_urls(neo4j_node_dict, entity=node_obj)
        self._track_pending_person_write(neo4j_node_dict)

        if self._enable_batching:
            self._repository.add_to_batch(
                "node",
                node_obj=neo4j_node_dict,
                sketch_id=self._sketch_id,
            )
        else:
            element_id = self._repository.create_node(
                node_obj=neo4j_node_dict,
                sketch_id=self._sketch_id,
            )
            self._after_node_write(element_id)
            return element_id

    def get_sketch_graph(self) -> GraphData:
        graph_data = self.repository.get_sketch_graph(self.sketch_id)
        nodes = GraphSerializer.deserialize_nodes(
            graph_data.get("nodes", []), type_resolver=self._type_resolver
        )
        edges = GraphSerializer.deserialize_edges(graph_data.get("edges", []))
        return GraphData(nodes=nodes, edges=edges)

    def get_nodes_by_ids(self, node_ids: List[str]) -> List[GraphNode]:
        nodes = self.repository.get_nodes_by_ids(node_ids, self.sketch_id)
        return GraphSerializer.deserialize_nodes(
            nodes, type_resolver=self._type_resolver
        )

    def get_nodes_by_ids_for_task(self, node_ids: List[str]) -> List[BaseModel]:
        nodes = self.get_nodes_by_ids(node_ids)
        return [GraphSerializer.graph_node_to_flowsint_type(node) for node in nodes]

    def create_relationship(
        self,
        from_obj: BaseModel,
        to_obj: BaseModel,
        rel_label: str = "IS_RELATED_TO",
        properties: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Create a relationship between two nodes.

        Supports 1 signature:
         - Pydantic objects: create_relationship(obj1, obj2, "rel_label")

        Args:
            from_obj: A GraphNode object (source)
            to_obj: A GraphNode object (target)
            rel_label: Relationship label (ex: "IS_CONNECTED_TO")
            **properties: Additional relationship properties
        """

        neo4j_rel_dict: GraphDict = GraphSerializer.graph_edge_to_neo4j_dict(
            from_obj, to_obj, rel_label, properties=properties
        )

        if self._enable_batching:
            self._repository.add_to_batch(
                "relationship",
                rel_obj=neo4j_rel_dict,
                sketch_id=self._sketch_id,
            )
        else:
            self._repository.create_relationship(
                rel_obj=neo4j_rel_dict,
                sketch_id=self._sketch_id,
            )

    def create_relationship_by_element_id(
        self,
        from_element_id: str,
        to_element_id: str,
        rel_label: str = "IS_RELATED_TO",
        properties: Optional[Dict[str, Any]] = None,
    ):
        return self._repository.create_relationship_by_element_id(
            from_element_id=from_element_id,
            to_element_id=to_element_id,
            rel_label=rel_label,
            sketch_id=self._sketch_id,
            properties=properties,
        )

    def get_neighbors(self, node_id: str) -> GraphData:
        graph_data = self._repository.get_neighbors(
            node_id=node_id,
            sketch_id=self._sketch_id,
        )
        nodes = GraphSerializer.deserialize_nodes(
            graph_data.get("nodes", []), type_resolver=self._type_resolver
        )
        edges = GraphSerializer.deserialize_edges(graph_data.get("edges", []))
        return GraphData(nodes=nodes, edges=edges)

    def update_node(self, element_id: str, updates: Dict[str, Any]) -> str | None:
        flatten_updates = GraphSerializer.flatten(updates)
        self._normalize_person_name_updates(flatten_updates)
        # Track K5: maiden-name updates derive variants in the
        # same write. (Creation is guarded; updates are the
        # investigator's repair path and stay unguarded.)
        self._derive_maiden_variants_update(element_id, flatten_updates)
        """Update a node by its element ID."""
        result = self._repository.update_node(
            element_id=element_id,
            updates=flatten_updates,
            sketch_id=self._sketch_id,
        )
        self._after_node_write(element_id)
        return result

    def update_nodes_positions(self, positions: List[Dict[str, Any]]) -> int:
        """Update positions (x, y) for multiple nodes in batch."""
        return self._repository.update_nodes_positions(
            positions=positions,
            sketch_id=self._sketch_id,
        )

    def delete_nodes(self, node_ids: List[str]) -> int:
        """Delete nodes by their element IDs."""
        return self._repository.delete_nodes(
            node_ids=node_ids,
            sketch_id=self._sketch_id,
        )

    def delete_relationships(self, relationship_ids: List[str]) -> int:
        """Delete relationships by their element IDs."""
        return self._repository.delete_relationships(
            relationship_ids=relationship_ids,
            sketch_id=self._sketch_id,
        )

    def restore_nodes(self, node_ids: List[str]) -> int:
        """Undo a soft delete of nodes (clear deleted_at)."""
        restore = getattr(self._repository, "restore_nodes", None)
        if restore is None:
            return 0
        return restore(node_ids=node_ids, sketch_id=self._sketch_id)

    def restore_relationships(self, relationship_ids: List[str]) -> int:
        """Undo a soft delete of relationships (clear deleted_at)."""
        restore = getattr(self._repository, "restore_relationships", None)
        if restore is None:
            return 0
        return restore(
            relationship_ids=relationship_ids, sketch_id=self._sketch_id
        )

    def delete_all_sketch_nodes(self) -> int:
        """Delete all nodes and relationships for the sketch."""
        return self._repository.delete_all_sketch_nodes(
            sketch_id=self._sketch_id,
        )

    def update_relationship(
        self, element_id: str, properties: Dict[str, Any]
    ) -> Dict[str, Any] | None:
        """Update a relationship by its element ID."""
        return self._repository.update_relationship(
            element_id=element_id,
            rel_obj=properties,
            sketch_id=self._sketch_id,
        )

    def merge_nodes(
        self,
        old_node_ids: List[str],
        new_node_data: Dict[str, Any],
        new_node_id: str | None = None,
    ) -> str | None:
        """Merge multiple nodes into one, transferring all relationships."""
        return self._repository.merge_nodes(
            old_node_ids=old_node_ids,
            new_node_data=new_node_data,
            new_node_id=new_node_id,
            sketch_id=self._sketch_id,
        )

    def batch_create_nodes(self, nodes: List[GraphDict]) -> Dict[str, Any]:
        """Create multiple nodes in a single batch transaction.

        Track K2/K5 apply per node (name repair, variant-
        duplicate guard, maiden derivation) before the batch
        write; a refused node raises ValidationError and the
        batch does not proceed.
        """
        for node_dict in nodes:
            self._normalize_person_names(node_dict)
            self._guard_variant_duplicate(node_dict, enricher_path=False)
            self._derive_maiden_variants_flat(node_dict)
            self._track_pending_person_write(node_dict)
        return self._repository.batch_create_nodes(
            nodes=nodes,
            sketch_id=self._sketch_id,
        )

    def batch_create_edges_by_element_id(
        self, edges: List[GraphDict]
    ) -> Dict[str, Any]:
        """Create multiple edges using element IDs in a single batch transaction."""
        return self._repository.batch_create_edges_by_element_id(
            edges=edges,
            sketch_id=self._sketch_id,
        )

    def log_graph_message(self, message: str) -> None:
        """
        Log a graph operation message.

        Args:
            message: Message to log
        """
        if self._logger:
            self._logger.graph_append(self._sketch_id, {"message": message})

    def flush(self) -> None:
        """Flush any pending batch operations."""
        if self._enable_batching:
            self._repository.flush_batch()

    def query(self, cypher: str, parameters: Dict[str, Any] = None) -> list:
        """
        Execute a custom Cypher query.

        Args:
            cypher: Cypher query string
            parameters: Query parameters

        Returns:
            List of result records
        """
        return self._repository.query(cypher, parameters)

    def set_batch_size(self, size: int) -> None:
        """
        Set the batch size for operations.

        Args:
            size: Number of operations to batch
        """
        self._repository.set_batch_size(size)

    def __enter__(self):
        """Context manager entry."""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit - auto-flush batch."""
        if exc_type is None:
            self.flush()


def create_graph_service(
    sketch_id: str,
    enable_batching: bool = True,
    type_resolver: Optional[TypeResolver] = None,
) -> GraphService:
    """
    Factory function to create a GraphService instance with Neo4j repository.

    This is the recommended way to create a GraphService for production use.
    For testing, inject an InMemoryGraphRepository or mock directly into GraphService.

    Args:
        sketch_id: Investigation sketch ID
        enable_batching: Enable batch operations
        type_resolver: Optional callable to resolve custom types by name

    Returns:
        Configured GraphService instance
    """
    # Import Logger here to avoid circular imports
    from flowsint_core.core.logger import Logger

    # Neo4jGraphRepository uses Neo4jConnection.get_instance() singleton
    repository = Neo4jGraphRepository()

    return GraphService(
        sketch_id=sketch_id,
        repository=repository,
        logger=Logger,
        enable_batching=enable_batching,
        type_resolver=type_resolver,
    )
