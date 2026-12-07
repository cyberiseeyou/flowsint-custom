import json
import os
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, TypeAdapter, ValidationError, create_model
from pydantic.config import ConfigDict

from ..utils import resolve_type
from .graph import GraphService, create_graph_service
from .logger import Logger
from .vault import VaultProtocol


class InvalidEnricherParams(Exception):
    pass


def build_params_model(params_schema: list) -> BaseModel:
    """
    Build a strict Pydantic model from a params_schema.
    Unknown fields will raise a validation error.

    Note: Vault secrets are always optional in the Pydantic model to allow
    for deferred configuration. Required validation happens after vault resolution.
    """
    fields: Dict[str, Any] = {}

    for param in params_schema:
        name = param["name"]
        type = str  # You can later enhance this to support int, bool, etc.
        required = param.get("required", False)
        param_type = param.get("type", "string")

        # Vault secrets are always optional in Pydantic validation
        # Required validation happens after vault resolution
        if param_type == "vaultSecret":
            default = param.get("default", None)
        else:
            default = ... if required else param.get("default")
        # ParamsModel fields are all str (see above); a numeric or
        # boolean schema default (0, 3, False) would fail pydantic
        # validation and kill the enricher before scan() runs
        # (live failure 2026-12-01: username_to_whatsmyname).
        # Normalize defaults to str; enrichers int()/bool-parse.
        if default is not None and default is not ... and not isinstance(default, str):
            default = str(default)

        fields[name] = (
            Optional[type],
            Field(default=default, description=param.get("description", "")),
        )

    model = create_model("ParamsModel", __config__=ConfigDict(extra="forbid"), **fields)

    return model


class Enricher(ABC):
    """
    Abstract base class for all enrichers.

    ## InputType and OutputType Pattern

    Enrichers only need to define InputType and OutputType as class attributes.
    The base class automatically handles schema generation:

    ```python
    from typing import List
    from flowsint_types import Domain
    from flowsint_types import Ip

    class MyEnricher(Enricher):
        # Define types as class attributes (base types, not lists)
        InputType = Domain
        OutputType = Ip

        @classmethod
        def name(cls):
            return "my_enricher"

        @classmethod
        def category(cls):
            return "Domain"

        @classmethod
        def key(cls):
            return "domain"

        # preprocess receives a list and returns a list of validated InputType instances
        def preprocess(self, data: List) -> List[InputType]:
            # Generic implementation handles validation automatically
            return super().preprocess(data)

        # scan receives a list of InputType and returns a list of OutputType
        async def scan(self, data: List[InputType]) -> List[OutputType]:
            results: List[OutputType] = []
            # ... implementation
            return results

    # Make types available at module level for easy access
    InputType = MyEnricher.InputType
    OutputType = MyEnricher.OutputType
    ```

    The base class automatically provides:
    - Generic preprocess() that validates inputs using InputType
    - input_schema() method using InputType
    - output_schema() method using OutputType
    - Error handling for missing type definitions
    - Consistent schema generation across all enrichers

    Subclasses can override input_schema() or output_schema() if needed for special cases.
    """

    # Abstract type aliases that must be defined in subclasses for runtime use
    InputType = NotImplemented
    OutputType = NotImplemented

    # Terminal job outcome override. An enricher that ran cleanly
    # but could not check every applicable source (prerequisite
    # enrichers still needed) sets this to a dict with
    # status="incomplete", a reason, and suggested_prerequisites;
    # the Celery task wrapper then closes the job INCOMPLETE
    # instead of SUCCEEDED. None means a normal succeeded close.
    _job_outcome = None

    def __init__(
        self,
        sketch_id: Optional[str] = None,
        scan_id: Optional[str] = None,
        params_schema: Optional[List[Dict[str, Any]]] = None,
        vault: Optional[VaultProtocol] = None,
        params: Optional[Dict[str, Any]] = None,
        graph_service: Optional[GraphService] = None,
    ):
        self.scan_id = scan_id or "default"
        self.sketch_id = sketch_id or "system"
        self.vault = vault
        self.params_schema = params_schema or []
        self.ParamsModel = build_params_model(self.params_schema)
        self.params: Dict[str, Any] = params or {}
        # Per-run evidence capture (Track I3): enrichers record
        # sources/scorecards via record_evidence() during scan();
        # execute() always finalizes _evidence_payload from the
        # capture + result stamps so the task wrapper can write
        # automatic run evidence for every terminal outcome.
        self._job_outcome: Optional[Dict[str, Any]] = None
        self._evidence_capture: Dict[str, Any] = {}
        self._evidence_payload: Optional[Dict[str, Any]] = None

        # Initialize graph service (uses singleton connection by default)
        if graph_service:
            self._graph_service = graph_service
        else:
            self._graph_service = create_graph_service(
                sketch_id=self.sketch_id,
                enable_batching=True,
            )

        # Params is filled synchronously by the constructor. This params is generally constructed of
        # vaultSecret references, not the key directly. The idea is that the real key values are resolved after calling
        # async_init(), right before the execution.

    async def async_init(self):
        self.ParamsModel = build_params_model(self.params_schema)

        # Always resolve parameters, even if self.params is empty
        # This allows vault secrets to be fetched by name from params_schema
        resolved_params = self.resolve_params()
        # ParamsModel fields are str; coerce numeric/bool values
        # arriving from API/UI launches so validation cannot fail
        # on type alone.
        resolved_params = {
            k: (str(v) if v is not None and not isinstance(v, str) else v)
            for k, v in resolved_params.items()
        }

        # Strict validation after resolution
        try:
            validated = self.ParamsModel(**resolved_params)
            self.params = validated.model_dump()
        except ValidationError as e:
            raise InvalidEnricherParams(
                f"Enricher '{self.name()}' received invalid parameters: {e}"
            )

    def resolve_params(self) -> Dict[str, Any]:
        """Resolve declared params to concrete values.

        ``vaultSecret`` params resolve in order: the job owner's
        vault (by explicit reference, then by param name), then
        the process environment variable of the same name (keeps
        operator-configured deployments working), then the schema
        default. A required secret missing from both vault and
        environment raises.

        Returns:
            Resolved parameter values keyed by param name.
        """
        resolved = {}

        for param in self.params_schema:
            param_name = param["name"]
            param_type = param.get("type", "string")

            if param_type == "vaultSecret":
                # For vault secrets, try to get from vault by name or ID
                secret = None
                if self.vault is not None:
                    # First, check if user provided a specific vault ID in params
                    if param_name in self.params and self.params[param_name]:
                        secret = self.vault.get_secret(self.params[param_name])
                    # Otherwise, try to get the secret by the param name itself
                    if secret is None:
                        secret = self.vault.get_secret(param_name)

                # Environment fallback: an operator-configured
                # variable of the same name (e.g. EMAILREP_API_KEY
                # in the compose env) satisfies the secret when the
                # vault has no entry. Vault always wins.
                if secret is None:
                    env_value = os.environ.get(param_name)
                    if env_value:
                        secret = env_value

                if secret is not None:
                    resolved[param_name] = secret
                elif param.get("required", False):
                    raise Exception(
                        f"Required secret '{param_name}' is missing. "
                        f"Add a '{param_name}' key under Settings → "
                        "Vault, or set the environment variable of "
                        "the same name."
                    )

                # If no vault/env secret found, use default if available
                if param_name not in resolved and param.get("default") is not None:
                    resolved[param_name] = param["default"]
            else:
                # For non-vault params, use the provided value or default
                if param_name in self.params and self.params[param_name]:
                    resolved[param_name] = self.params[param_name]
                elif param.get("default") is not None:
                    resolved[param_name] = param["default"]

        return resolved

    @classmethod
    def required_params(self) -> bool:
        return False

    @classmethod
    @abstractmethod
    def name(cls) -> str:
        pass

    @classmethod
    def icon(cls) -> str | None:
        return None

    @classmethod
    @abstractmethod
    def category(cls) -> str:
        pass

    @classmethod
    @abstractmethod
    def key(cls) -> str:
        """Primary key on which the enricher operates (e.g. domain, IP, etc.)"""
        pass

    @classmethod
    def documentation(cls) -> str:
        """
        Return formatted markdown documentation for this enricher.
        Override this method to provide custom documentation.
        Falls back to cleaned docstring if not overridden.
        """
        import inspect

        return inspect.cleandoc(cls.__doc__ or "No documentation available.")

    @classmethod
    def input_schema(cls) -> Dict[str, Any]:
        """
        Generate input schema from InputType class attribute.
        Subclasses don't need to override this unless they have special requirements.
        """
        return cls.generate_input_schema()

    @classmethod
    def get_params_schema(cls) -> List[Dict[str, Any]]:
        """Can be overridden in subclasses to declare required parameters"""
        return []

    @classmethod
    def output_schema(cls) -> Dict[str, Any]:
        """
        Generate output schema from OutputType class attribute.
        Subclasses don't need to override this unless they have special requirements.
        """
        return cls.generate_output_schema()

    @classmethod
    def generate_input_schema(cls) -> Dict[str, Any]:
        """
        Helper method to generate input schema from InputType class attribute.

        Raises:
            NotImplementedError: If InputType is not defined in the subclass
        """
        if cls.InputType is NotImplemented:
            raise NotImplementedError(f"InputType must be defined in {cls.__name__}")

        adapter = TypeAdapter(cls.InputType)
        schema = adapter.json_schema()

        # Handle different schema structures
        # Check for direct properties first (even if $defs exists for nested types)
        if "properties" in schema and "title" in schema:
            # Direct type definition (e.g., Domain, Ip, Website)
            return {
                "type": schema.get("title", "Any"),
                "properties": [
                    {"name": prop, "type": resolve_type(info, schema)}
                    for prop, info in schema["properties"].items()
                ],
            }
        elif "$defs" in schema and schema["$defs"] and "$ref" in schema:
            # Reference to a type in $defs
            type_name = schema["$ref"].split("/")[-1]
            details = schema["$defs"][type_name]
            return {
                "type": type_name,
                "properties": [
                    {"name": prop, "type": resolve_type(info, schema)}
                    for prop, info in details["properties"].items()
                ],
            }
        else:
            # Fallback for unknown schema structures
            return {
                "type": schema.get("title", "Any"),
                "properties": [{"name": "value", "type": "object"}],
            }

    @classmethod
    def generate_output_schema(cls) -> Dict[str, Any]:
        """
        Helper method to generate output schema from OutputType class attribute.

        Raises:
            NotImplementedError: If OutputType is not defined in the subclass
        """
        if cls.OutputType is NotImplemented:
            raise NotImplementedError(f"OutputType must be defined in {cls.__name__}")

        adapter = TypeAdapter(cls.OutputType)
        schema = adapter.json_schema()

        # Handle different schema structures
        # Check for direct properties first (even if $defs exists for nested types)
        if "properties" in schema and "title" in schema:
            # Direct type definition (e.g., Domain, Ip, Website)
            return {
                "type": schema.get("title", "Any"),
                "properties": [
                    {"name": prop, "type": resolve_type(info, schema)}
                    for prop, info in schema["properties"].items()
                ],
            }
        elif "$defs" in schema and schema["$defs"] and "$ref" in schema:
            # Reference to a type in $defs
            type_name = schema["$ref"].split("/")[-1]
            details = schema["$defs"][type_name]
            return {
                "type": type_name,
                "properties": [
                    {"name": prop, "type": resolve_type(info, schema)}
                    for prop, info in details["properties"].items()
                ],
            }
        else:
            # Fallback for unknown schema structures
            return {
                "type": schema.get("title", "Any"),
                "properties": [{"name": "value", "type": "object"}],
            }

    @abstractmethod
    async def scan(self, values: List[str]) -> List[Dict[str, Any]]:
        pass

    def set_params(self, params: Dict[str, Any]) -> None:
        self.params = params

    def get_params(self) -> Dict[str, Any]:
        return self.params

    def get_secret(self, key_name: str, default: Any = None) -> Any:
        """
        Get a secret value by key name.
        The secret is automatically resolved from the vault during async_init.

        Args:
            key_name: The name of the secret parameter (e.g., "WHOXY_API_KEY")
            default: Default value if secret is not found

        Returns:
            The secret value from the vault, or default if not found
        """
        value = self.params.get(key_name, default)
        # If the value is None, return the default instead (allows fallback to env vars)
        return value if value is not None else default

    def preprocess(self, values: List) -> List:
        """
        Generic preprocess that validates and converts input using InputType.
        Automatically handles dicts, objects, and strings (using the model's primary field).
        Invalid items are skipped silently.

        Note: InputType should be defined as the base type (e.g., Ip, Domain),
        not as a List (e.g., List[Ip]). The preprocess method expects a list of values
        and returns a list of validated InputType instances.
        """
        if self.InputType is NotImplemented:
            return values

        base_type = self.InputType
        adapter = TypeAdapter(base_type)

        primary_field = None
        if issubclass(base_type, BaseModel):
            for name, field in base_type.model_fields.items():
                if field.json_schema_extra and field.json_schema_extra.get("primary"):
                    primary_field = name
                    break
            if primary_field is None:
                # fallback : premier champ requis ou premier champ disponible
                for name, field in base_type.model_fields.items():
                    if field.is_required():
                        primary_field = name
                        break
                if primary_field is None:
                    primary_field = next(iter(base_type.model_fields.keys()))

        cleaned = []

        for item in values:
            try:
                if isinstance(item, str) and primary_field:
                    item = {primary_field: item}

                validated = adapter.validate_python(item)
                cleaned.append(validated)
            except Exception:
                continue

        if len(cleaned) == 0:
            Logger.warn(
                self.sketch_id,
                {
                    "message": f"No valid input were provided to enricher '{self.name()}'."
                },
            )
            return values
        return cleaned

    def postprocess(
        self, results: List[Dict[str, Any]], input_data: List[str] = None
    ) -> List[Dict[str, Any]]:
        return results

    # --- Run evidence capture (Track I3) -------------------------

    def record_evidence(
        self,
        *,
        source_url: Optional[str] = None,
        source_urls: Any = None,
        payload: Optional[Dict[str, Any]] = None,
        payload_ref: Optional[str] = None,
        scorecard: Optional[Dict[str, Any]] = None,
        gate: Optional[Dict[str, Any]] = None,
        sources_checked: Optional[List[Any]] = None,
        sources_unchecked: Optional[List[Any]] = None,
        collected_at: Optional[str] = None,
        record_document_uuids: Optional[List[str]] = None,
        **extra: Any,
    ) -> None:
        """Record evidence detail for this run's automatic evidence.

        Enrichers call this during ``scan()`` when they know more
        than the returned nodes stamp (sources actually consulted,
        a gate scorecard, a payload reference). ``execute()``
        merges the capture with stamps extracted from the results
        into ``_evidence_payload``; the task wrapper turns that
        into the run's EvidenceRecord. Safe to call repeatedly —
        lists union, scalars overwrite.

        Args:
            source_url: Primary source URL consulted.
            source_urls: Additional source URLs (list or
                source-name -> URL mapping).
            payload: Raw payload summary (bounded when stored).
            payload_ref: Reference to the raw payload (scan id,
                record Document uuid, external id).
            scorecard: Person-verification gate scorecard.
            gate: Alias of ``scorecard``.
            sources_checked: Source names actually consulted.
            sources_unchecked: Sources not consulted (names or
                {source, reason} dicts).
            collected_at: ISO collection timestamp override.
            record_document_uuids: Graph record Documents written.
            **extra: Additional outcome fields to carry through.
        """
        capture = self._evidence_capture
        urls = self._capture_urls(capture)
        for candidate in [source_url] + self._url_candidates(source_urls):
            text = str(candidate or "").strip()
            if text and text not in urls:
                urls.append(text)
        if urls:
            capture["source_urls"] = urls
            capture["source_url"] = urls[0]
        if payload is not None:
            capture["payload"] = payload
            for candidate in (
                payload.get("source_url") if isinstance(payload, dict) else None,
            ):
                text = str(candidate or "").strip()
                if text and text not in urls:
                    urls.insert(0, text)
                    capture["source_urls"] = urls
                    capture["source_url"] = urls[0]
        if payload_ref:
            capture["payload_ref"] = payload_ref
        verdict = gate or scorecard
        if verdict is not None:
            capture["gate"] = verdict
        if sources_checked:
            checked = list(capture.get("sources_checked") or [])
            for entry in sources_checked:
                name = (
                    str(entry.get("source") or "").strip()
                    if isinstance(entry, dict)
                    else str(entry or "").strip()
                )
                if name and name not in checked:
                    checked.append(name)
            capture["sources_checked"] = checked
        if sources_unchecked:
            unchecked = list(capture.get("sources_unchecked") or [])
            known = {
                str(e.get("source") or "") if isinstance(e, dict) else str(e)
                for e in unchecked
            }
            for entry in sources_unchecked:
                name = (
                    str(entry.get("source") or "").strip()
                    if isinstance(entry, dict)
                    else str(entry or "").strip()
                )
                if name and name not in known:
                    unchecked.append(entry)
                    known.add(name)
            capture["sources_unchecked"] = unchecked
        if collected_at:
            capture["collected_at"] = collected_at
        if record_document_uuids:
            docs = list(capture.get("record_document_uuids") or [])
            for doc_uuid in record_document_uuids:
                if doc_uuid and str(doc_uuid) not in docs:
                    docs.append(str(doc_uuid))
            capture["record_document_uuids"] = docs
        for key, value in extra.items():
            if value is not None:
                capture[key] = value

    @staticmethod
    def _url_candidates(value: Any) -> List[Any]:
        """Flatten a source_urls value into candidate URL values."""
        if isinstance(value, dict):
            return list(value.values())
        if isinstance(value, (list, tuple)):
            return list(value)
        if value:
            return [value]
        return []

    @staticmethod
    def _capture_urls(capture: Dict[str, Any]) -> List[str]:
        """Current captured source URLs as a mutable list."""
        urls = [
            str(u).strip()
            for u in Enricher._url_candidates(capture.get("source_urls"))
            if str(u or "").strip()
        ]
        primary = str(capture.get("source_url") or "").strip()
        if primary and primary not in urls:
            urls.insert(0, primary)
        return urls

    def _extract_item_evidence(self, item: Any, sink: Dict[str, Any]) -> None:
        """Fold one result item's provenance stamps into ``sink``.

        Reads the I1 property names enrichers stamp on output
        nodes: ``source_url`` / ``source_urls``, ``source``,
        ``identity_verification``, ``collected_at``, and record
        Document markers (``doc_type`` / title).
        """
        urls = sink.setdefault("source_urls", [])
        for candidate in self._url_candidates(self._prop(item, "source_urls")):
            text = str(candidate or "").strip()
            if text and text not in urls:
                urls.append(text)
        primary = str(self._prop(item, "source_url") or "").strip()
        if primary and primary not in urls:
            urls.insert(0, primary)
        source_tag = str(self._prop(item, "source") or "").strip()
        if source_tag:
            checked = sink.setdefault("sources_checked", [])
            if source_tag not in checked:
                checked.append(source_tag)
        if sink.get("gate") is None:
            raw_gate = self._prop(item, "identity_verification")
            if isinstance(raw_gate, dict):
                sink["gate"] = raw_gate
            elif isinstance(raw_gate, str) and raw_gate.strip():
                try:
                    parsed = json.loads(raw_gate)
                except ValueError:
                    parsed = {"verdict": raw_gate.strip()}
                sink["gate"] = (
                    parsed if isinstance(parsed, dict) else {"verdict": parsed}
                )
        doc_type = str(self._prop(item, "doc_type") or "").lower()
        title = str(self._prop(item, "title") or "").lower()
        if any(
            marker in doc_type
            for marker in ("record", "leads", "search", "review", "coverage")
        ) or any(marker in title for marker in ("leads", "record:", "search:")):
            doc_uuid = self._prop(item, "uuid") or self._prop(item, "id")
            if doc_uuid:
                docs = sink.setdefault("record_document_uuids", [])
                if str(doc_uuid) not in docs:
                    docs.append(str(doc_uuid))
        stamp = self._prop(item, "collected_at")
        if isinstance(stamp, str) and stamp:
            current = sink.get("collected_at")
            if current is None or stamp > current:
                sink["collected_at"] = stamp

    def build_evidence_payload(
        self,
        results: Optional[List[Any]] = None,
        *,
        error: Optional[str] = None,
        reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Finalize this run's evidence payload for the task wrapper.

        Merges the ``record_evidence`` capture, provenance stamps
        extracted from ``results``, and any ``_job_outcome``
        source lists. Always returns a payload — no-match,
        gate-blocked, and failed runs carry attempt evidence too.

        Args:
            results: Postprocessed scan results, when available.
            error: Failure text for crashed runs.
            reason: Outcome reason (incomplete / blocked runs).

        Returns:
            Outcome dict for ``create_run_evidence``.
        """
        payload: Dict[str, Any] = {}
        extracted: Dict[str, Any] = {}
        for item in results or []:
            try:
                self._extract_item_evidence(item, extracted)
            except Exception:  # noqa: BLE001 - extraction is additive
                continue
        outcome = self._job_outcome if isinstance(self._job_outcome, dict) else {}
        # Result stamps first, explicit capture wins, job-outcome
        # source lists union in.
        for fragment in (extracted, self._evidence_capture):
            for key, value in fragment.items():
                if value is None:
                    continue
                if key in ("source_urls", "sources_checked",
                           "record_document_uuids"):
                    merged = list(payload.get(key) or [])
                    for entry in value or []:
                        if entry not in merged:
                            merged.append(entry)
                    payload[key] = merged
                elif key == "sources_unchecked":
                    merged_unchecked = list(payload.get(key) or [])
                    known = {
                        str(e.get("source") or "")
                        if isinstance(e, dict) else str(e)
                        for e in merged_unchecked
                    }
                    for entry in value or []:
                        name = (
                            str(entry.get("source") or "")
                            if isinstance(entry, dict) else str(entry or "")
                        )
                        if name and name not in known:
                            merged_unchecked.append(entry)
                            known.add(name)
                    payload[key] = merged_unchecked
                elif value != "" and value != []:
                    payload[key] = value
        for key in ("sources_checked", "sources_unchecked"):
            extra_entries = outcome.get(key) or []
            if extra_entries:
                if key == "sources_checked":
                    merged = list(payload.get(key) or [])
                    for entry in extra_entries:
                        name = (
                            str(entry.get("source") or "").strip()
                            if isinstance(entry, dict)
                            else str(entry or "").strip()
                        )
                        if name and name not in merged:
                            merged.append(name)
                    payload[key] = merged
                else:
                    merged_unchecked = list(payload.get(key) or [])
                    known = {
                        str(e.get("source") or "")
                        if isinstance(e, dict) else str(e)
                        for e in merged_unchecked
                    }
                    for entry in extra_entries:
                        name = (
                            str(entry.get("source") or "")
                            if isinstance(entry, dict) else str(entry or "")
                        )
                        if name and name not in known:
                            merged_unchecked.append(entry)
                            known.add(name)
                    payload[key] = merged_unchecked
        if payload.get("source_urls"):
            payload["source_url"] = payload["source_urls"][0]
        if outcome.get("suggested_prerequisites"):
            payload["suggested_prerequisites"] = list(
                outcome["suggested_prerequisites"]
            )
        if reason:
            payload["reason"] = reason
        elif outcome.get("reason"):
            payload["reason"] = str(outcome["reason"])
        if error:
            payload["error"] = error
        elif outcome.get("error"):
            payload["error"] = str(outcome["error"])
        if not payload.get("payload_ref"):
            docs = payload.get("record_document_uuids") or []
            if docs:
                payload["payload_ref"] = str(docs[0])
            elif self.scan_id and self.scan_id != "default":
                payload["payload_ref"] = f"scan:{self.scan_id}"
        if not payload.get("collected_at"):
            payload["collected_at"] = datetime.now(timezone.utc).isoformat()
        payload.setdefault("sources_checked", [])
        payload.setdefault("sources_unchecked", [])
        self._evidence_payload = payload
        return payload

    @staticmethod
    def _prop(item: Any, key: str) -> Any:
        """Read a property from a type object or a node dict."""
        if isinstance(item, dict):
            value = item.get(key)
            if value is None:
                props = item.get("nodeProperties") or {}
                value = props.get(key)
            return value
        return getattr(item, key, None)

    @staticmethod
    def _is_individual(item: Any) -> bool:
        """True when the input represents a person (Individual).

        Custom types extending Individual count: dynamic subclasses
        carry ``Individual`` in their MRO, and serialized dicts
        carry the ``custom_base_type`` stamp. Person treatment is
        fail-closed, so derived types never slip past the role
        gate by wearing a different type name.
        """
        if any(cls.__name__ == "Individual" for cls in type(item).__mro__):
            return True
        stamped_base = Enricher._prop(item, "custom_base_type")
        if str(stamped_base or "").strip().lower() == "individual":
            return True
        if isinstance(item, dict):
            node_type = (
                item.get("type") or item.get("nodeType") or item.get("node_type")
            )
            if str(node_type or "").strip().lower() == "individual":
                return True
            props = item.get("nodeProperties") or {}
            return "full_name" in props or "full_name" in item
        return False

    def _project_inherited_inputs(self, values: List[Any]) -> List[Any]:
        """Project custom-type inputs onto this enricher's InputType.

        A node of a custom type extending this enricher's base
        type (e.g. PersonOfInterest -> Individual) arrives with
        custom field names (``dob``, ``cell``). Semantic
        projection fills the base schema's canonical fields
        (``birth_date``, ``phone_numbers``) plus gate anchors, so
        preprocess/scan see the shape they were written for.
        Projection is additive and fail-soft per item: on any
        error the original item continues (the role gate still
        treats stamped derived persons as persons).

        Args:
            values: Raw execute() inputs (dicts, models, strings).

        Returns:
            Inputs with matching custom-type items projected.
        """
        input_type = self.InputType
        if input_type is NotImplemented or not isinstance(input_type, type):
            return values
        wanted = input_type.__name__.lower()
        try:
            from .custom_type_projection import project_serialized_entity
        except Exception:  # noqa: BLE001 - projection is additive
            return values
        projected: List[Any] = []
        for item in values or []:
            try:
                if isinstance(item, dict):
                    stamped = str(
                        item.get("custom_base_type") or ""
                    ).strip().lower()
                    if stamped == wanted:
                        projected.append(project_serialized_entity(item))
                    else:
                        projected.append(item)
                elif isinstance(item, BaseModel):
                    stamped = str(
                        getattr(item, "custom_base_type", "") or ""
                    ).strip().lower()
                    if stamped == wanted and type(item) is not input_type:
                        dumped = item.model_dump(
                            mode="json", serialize_as_any=True
                        )
                        projected.append(project_serialized_entity(dumped))
                    else:
                        projected.append(item)
                else:
                    projected.append(item)
            except Exception as exc:  # noqa: BLE001 - keep original
                Logger.warn(
                    self.sketch_id,
                    {"message": (
                        f"Enricher {self.name()}: custom-type "
                        f"projection failed ({exc}); using the "
                        "unprojected input."
                    )},
                )
                projected.append(item)
        return projected

    def _primary_field_name(self) -> Optional[str]:
        """Primary input field name for this enricher's InputType.

        Mirrors preprocess(): the field flagged ``primary`` in its
        JSON-schema extras, else the first required field, else
        the first declared field. None when InputType is unset
        or not a pydantic model.
        """
        base_type = self.InputType
        if base_type is NotImplemented or not (
            isinstance(base_type, type) and issubclass(base_type, BaseModel)
        ):
            return None
        for name, field in base_type.model_fields.items():
            if field.json_schema_extra and field.json_schema_extra.get("primary"):
                return name
        for name, field in base_type.model_fields.items():
            if field.is_required():
                return name
        return next(iter(base_type.model_fields.keys()), None)

    def _primary_value(self, item: Any) -> Any:
        """The item's primary-field value (str/dict/object safe).

        Individuals are the one soft spot: ``full_name`` is the
        primary field but optional, and a node carrying only
        first/last name parts is still enrichable — synthesize
        the full name from parts before judging it empty.
        """
        if isinstance(item, str):
            return item
        field = self._primary_field_name()
        if field is None:
            return item
        value = self._prop(item, field)
        if self._is_empty_primary(value) and field == "full_name":
            parts = [
                str(self._prop(item, part) or "").strip()
                for part in ("first_name", "middle_name", "last_name")
            ]
            joined = " ".join(part for part in parts if part)
            if joined:
                return joined
        return value

    @staticmethod
    def _is_empty_primary(value: Any) -> bool:
        """True when a primary value carries nothing to enrich."""
        if value is None:
            return True
        if isinstance(value, str):
            return not value.strip()
        if isinstance(value, (list, tuple, set, dict)):
            return len(value) == 0
        return False

    def _partition_usable_inputs(
        self, items: List[Any]
    ) -> tuple[List[Any], int]:
        """Split preprocessed inputs into usable vs empty-primary.

        An input whose primary field is empty (a Username node
        with no ``value``, an Email with no address) gives the
        enricher nothing to act on. Historically such inputs
        flowed into scan(), were skipped one by one, and the job
        closed SUCCEEDED with zero results — a silent no-op the
        investigator could not distinguish from "checked, found
        nothing" (live bug, 2026-12-02). They are partitioned
        out here so execute() can close the job INCOMPLETE with
        the reason when nothing usable remains.

        Returns:
            (usable_items, dropped_empty_count).
        """
        if self.name() == "enricher_orchestrator":
            return items, 0
        if self._primary_field_name() is None:
            return items, 0
        usable: List[Any] = []
        dropped = 0
        for item in items:
            if self._is_empty_primary(self._primary_value(item)):
                dropped += 1
                label = (
                    getattr(item, "label", None)
                    or getattr(item, "nodeLabel", None)
                    or type(item).__name__
                )
                Logger.warn(
                    self.sketch_id,
                    {"message": (
                        f"Enricher {self.name()} skipped '{label}': "
                        f"empty primary input "
                        f"('{self._primary_field_name()}'). The node "
                        "carries no value to enrich."
                    )},
                )
            else:
                usable.append(item)
        return usable, dropped

    @classmethod
    def _enrichment_blocked(cls, item: Any) -> bool:
        """Investigation-role gate, enforced for every enricher.

        Individual inputs are fail-closed with two authorized roles:
        an explicitly authorized primary subject or a family member
        (relatives are unrestricted — Mat, 2026-12-01), each with
        enrichment_allowed true (bool True, "true", or 1). Associates,
        candidates, witnesses, and legacy unclassified Individuals
        are graph evidence, not enrichment targets, until an
        investigator designates them primary_subject/family_member.

        Non-Individual inputs (Phone, Email, Location, ...) pass
        unless enrichment_allowed is explicitly false.
        """
        allowed = cls._prop(item, "enrichment_allowed")
        if cls._is_individual(item):
            role = str(cls._prop(item, "investigation_role") or "").strip().lower()
            allowed_ok = (
                allowed is True
                or (
                    isinstance(allowed, str)
                    and allowed.strip().lower() in {"true", "1", "yes"}
                )
                or (allowed == 1 and not isinstance(allowed, bool))
            )
            return not (allowed_ok and role in {"primary_subject", "family_member"})
        if allowed is False:
            return True
        return isinstance(allowed, str) and allowed.strip().lower() == "false"

    async def execute(self, values: List[Any]) -> List[Dict[str, Any]]:
        if self.name() != "enricher_orchestrator":
            Logger.info(self.sketch_id, {"message": f"Enricher {self.name()} started."})
        try:
            await self.async_init()
            # Custom-type inheritance: project derived-type inputs
            # (PersonOfInterest -> Individual) onto the base schema
            # before preprocess so canonical fields and gate
            # anchors are present.
            values = self._project_inherited_inputs(values)
            preprocessed = self.preprocess(values)
            # Empty-primary guard: inputs with no primary value
            # (e.g. a Username node whose `value` is blank) can
            # never produce results. Partition them out before
            # the role gate so a run of nothing-but-empty inputs
            # closes INCOMPLETE with the reason instead of
            # silently succeeding with zero records.
            preprocessed, dropped_empty = self._partition_usable_inputs(
                preprocessed
            )
            # Investigation-role gate: Individual inputs must be
            # explicitly authorized primary subjects (fail-closed);
            # related people are graph evidence, not enrichment
            # targets. Enforced here so it covers every enricher,
            # custom and upstream alike.
            allowed = []
            gate_blocked = 0
            for item in preprocessed:
                if self._enrichment_blocked(item):
                    gate_blocked += 1
                    label = (
                        getattr(item, "label", None)
                        or getattr(item, "full_name", None)
                        or type(item).__name__
                    )
                    Logger.warn(
                        self.sketch_id,
                        {"message": (
                            f"Enricher {self.name()} skipped '{label}': "
                            "not an authorized primary subject or family "
                            "member (investigation_role/enrichment_allowed). "
                            "Designate the node primary_subject or "
                            "family_member with enrichment_allowed=true "
                            "to enrich it. Associates stay restricted."
                        )},
                    )
                else:
                    allowed.append(item)
            preprocessed = allowed
            if not preprocessed:
                # Nothing usable reached scan(). That is never a
                # silent success: close INCOMPLETE and say why.
                reasons: List[str] = []
                if not values:
                    reasons.append("no input nodes were provided")
                if dropped_empty:
                    reasons.append(
                        f"{dropped_empty} input node(s) had an empty "
                        f"primary value ('{self._primary_field_name()}') "
                        "— nothing to enrich"
                    )
                if gate_blocked:
                    reasons.append(
                        f"{gate_blocked} input node(s) blocked by the "
                        "investigation-role gate (not primary_subject "
                        "or family_member with enrichment_allowed)"
                    )
                if not reasons:
                    reasons.append(
                        "no valid input nodes remained after preprocessing"
                    )
                reason = (
                    f"enricher {self.name()} did not run: "
                    + "; ".join(reasons)
                )
                Logger.error(self.sketch_id, {"message": reason})
                self._job_outcome = {
                    "status": "incomplete",
                    "reason": reason,
                    "sources_checked": [],
                    "sources_unchecked": [],
                    "suggested_prerequisites": [],
                }
                # Attempt evidence: a gate-blocked / empty-input
                # run still leaves a trace of what was tried.
                self.build_evidence_payload([], reason=reason)
                if self._evidence_payload is not None:
                    self._evidence_payload["input_gate"] = {
                        "dropped_empty": dropped_empty,
                        "gate_blocked": gate_blocked,
                        "inputs_provided": len(values or []),
                    }
                return []
            results = await self.scan(preprocessed)
            processed = self.postprocess(results, preprocessed)

            # Direct-fetch audit: enrichers record each stored-URL
            # fetch via record_direct_fetch(); fold it into the
            # job outcome (when the enricher set one) and log it
            # either way, so the run is auditable as
            # direct_fetch=true + url.
            direct_events = getattr(self, "_direct_fetch_events", None) or []
            for event in direct_events:
                Logger.info(
                    self.sketch_id,
                    {"message": (
                        f"Enricher {self.name()} direct_fetch=true "
                        f"url={event.get('url')} "
                        f"verified={'true' if event.get('verified') else 'false'}"
                    )},
                )
            if direct_events and isinstance(self._job_outcome, dict):
                self._job_outcome.setdefault("direct_fetch", True)
                self._job_outcome.setdefault(
                    "direct_url", direct_events[-1].get("url")
                )
                self._job_outcome.setdefault(
                    "direct_fetch_events", direct_events
                )
            elif direct_events:
                # Succeeded close: still carry the audit keys so
                # the job outcome records direct_fetch=true + url
                # (finalize merges them onto the succeeded job).
                self._job_outcome = {
                    "status": "succeeded",
                    "direct_fetch": True,
                    "direct_url": direct_events[-1].get("url"),
                    "direct_fetch_events": direct_events,
                }

            # Flush any pending batch operations
            self._graph_service.flush()

            # Always finalize an evidence payload: no-match runs
            # (empty results) still record what was checked.
            self.build_evidence_payload(processed)

            if self.name() != "enricher_orchestrator":
                Logger.completed(
                    self.sketch_id, {"message": f"Enricher {self.name()} finished."}
                )

            return processed

        except Exception as e:
            # A crash is a failed run, never a silent success:
            # the task wrapper closes the job FAILED (retryable)
            # and writes attempt evidence with the error and the
            # sources tried before the failure.
            error = f"{type(e).__name__}: {e}"
            if self.name() != "enricher_orchestrator":
                Logger.error(
                    self.sketch_id,
                    {"message": f"Enricher {self.name()} errored: {str(e)}"},
                )
            captured_checked = list(
                self._evidence_capture.get("sources_checked") or []
            )
            self._job_outcome = {
                "status": "failed",
                "error": error,
                "reason": f"enricher {self.name()} failed: {e}",
                "sources_checked": captured_checked,
                "sources_unchecked": list(
                    self._evidence_capture.get("sources_unchecked") or []
                ),
                "suggested_prerequisites": [],
            }
            self.build_evidence_payload([], error=error)
            return []

    def create_node(self, node_obj) -> None:
        """
        Create a single Neo4j node.

        The following properties are automatically added to every node:
        - type: Lowercase version of node_type
        - sketch_id: Current sketch ID from enricher context
        - label: Automatically computed by FlowsintType, or defaults to key_value if not provided
        - created_at: ISO 8601 UTC timestamp (only on creation, not updates)

        Use Pydantic object directly:
            ```python
            self.create_node(ip)
            ```

        Args:
            node_obj: Either a Pydantic object or node label string
            **properties: Additional node properties or overrides
        """
        self._graph_service.create_node_from_flowsint_type(node_obj=node_obj)

    def create_relationship(
        self,
        from_obj,
        to_obj,
        rel_label="IS_RELATED_TO",
        properties=None,
    ) -> None:
        """
        Create a relationship between two nodes.

        Best Practice - Use Pydantic objects directly:
            ```python
            self.create_relationship(individual, domain, "HAS_DOMAIN")
            self.create_relationship(email, breach, "FOUND_IN_BREACH")
            ```

        Args:
            from_obj: Either a Pydantic object (source) or source node label
            to_obj: Either a Pydantic object (target) or source node key property
            rel_label: Either relationship type (Pydantic) or source node key value
        """
        self._graph_service.create_relationship(
            from_obj=from_obj, to_obj=to_obj, rel_label=rel_label,
            properties=properties,
        )

    def log_graph_message(self, message: str) -> None:
        """
        Log a graph operation message.

        Args:
            message: Message to log
        """
        self._graph_service.log_graph_message(message)

    # -- Source-record URL persistence (Track I1) -------------------
    #
    # Nodes created from a source record carry the record's URL
    # (source_url / source_urls / source_url_by_enricher) so a
    # later run direct-fetches the correct record instead of
    # searching again. Logic lives in core.source_url; these
    # methods adapt it to node objects/dicts.

    @staticmethod
    def _source_url_props(node_obj: Any) -> Dict[str, Any]:
        """Mutable property dict view of a node object or dict."""
        if isinstance(node_obj, dict):
            props = node_obj.get("nodeProperties")
            return props if isinstance(props, dict) else node_obj
        return {
            key: getattr(node_obj, key, None)
            for key in (
                "source_url", "source_urls", "source_url_by_enricher",
                "source_url_suspect", "source_url_suspect_url",
                "source_url_suspect_reason", "source_url_suspect_at",
                "tps_url",
            )
        }

    def attach_source_url(
        self,
        node_obj: Any,
        url: Optional[str],
        source: Optional[str] = None,
        primary: bool = True,
        own_record: bool = True,
    ) -> bool:
        """Store a source record's URL on a node being written.

        Call for every node created from a record: the subject
        (``own_record=True`` — later runs of this enricher may
        direct-fetch the URL) and identifier/relative nodes
        (``own_record=False`` unless the URL is that node's own
        record page). Returns True when a stored value changed.
        """
        from .source_url import attach_source_url as _attach

        props = self._source_url_props(node_obj)
        changed = _attach(
            props, url, enricher=self.name(), source=source,
            primary=primary, own_record=own_record,
        )
        if changed and not isinstance(node_obj, dict):
            for key, value in props.items():
                if value is not None:
                    setattr(node_obj, key, value)
        return changed

    def direct_url_for(
        self, node_obj: Any, source: Optional[str] = None
    ) -> Optional[str]:
        """Stored record URL this enricher may direct-fetch, if any."""
        from .source_url import direct_url_for as _direct_url_for

        return _direct_url_for(
            self._source_url_props(node_obj),
            enricher=self.name(), source=source,
        )

    def mark_source_url_suspect(
        self, node_obj: Any, url: Optional[str], reason: str
    ) -> None:
        """Flag a direct-fetched URL the verification gate rejected."""
        from .source_url import mark_source_url_suspect as _mark

        props = self._source_url_props(node_obj)
        _mark(props, url, reason)
        if not isinstance(node_obj, dict):
            for key, value in props.items():
                if value is not None:
                    setattr(node_obj, key, value)

    def record_direct_fetch(
        self, url: str, source: Optional[str] = None, verified: bool = False
    ) -> None:
        """Record a stored-URL fetch for the job outcome audit."""
        events = getattr(self, "_direct_fetch_events", None)
        if events is None:
            events = []
            self._direct_fetch_events = events  # type: ignore[attr-defined]
        events.append({
            "direct_fetch": True,
            "url": url,
            "source": source,
            "verified": bool(verified),
        })

    @property
    def graph_service(self) -> GraphService:
        """
        Get the graph service instance.

        Returns:
            GraphService instance for advanced operations
        """
        return self._graph_service
