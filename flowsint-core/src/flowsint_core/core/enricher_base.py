import os
from abc import ABC, abstractmethod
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
                return []
            results = await self.scan(preprocessed)
            processed = self.postprocess(results, preprocessed)

            # Flush any pending batch operations
            self._graph_service.flush()

            if self.name() != "enricher_orchestrator":
                Logger.completed(
                    self.sketch_id, {"message": f"Enricher {self.name()} finished."}
                )

            return processed

        except Exception as e:
            if self.name() != "enricher_orchestrator":
                Logger.error(
                    self.sketch_id,
                    {"message": f"Enricher {self.name()} errored: {str(e)}"},
                )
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

    @property
    def graph_service(self) -> GraphService:
        """
        Get the graph service instance.

        Returns:
            GraphService instance for advanced operations
        """
        return self._graph_service
