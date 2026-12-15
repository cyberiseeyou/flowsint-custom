from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from flowsint_core.core.celery import celery
from flowsint_core.core.flow_limits import resolve_max_step_inputs
from flowsint_core.core.flow_schema import (
    ensure_step_ids,
    validate_flow_conditions,
)
from flowsint_core.core.graph import create_graph_service
from flowsint_core.core.models import Profile, Sketch
from flowsint_core.core.postgre_db import get_db
from flowsint_core.core.services import (
    NotFoundError,
    PermissionDeniedError,
    create_flow_execution_service,
    create_flow_seed_service,
    create_enrichment_authorization_service,
    create_flow_service,
)
from flowsint_core.core.services.type_registry_service import (
    create_type_registry_service,
)
from flowsint_core.core.types import FlowBranch, FlowEdge, FlowNode, FlowStep
from flowsint_core.utils import extract_input_schema_flow
from flowsint_enrichers import ENRICHER_REGISTRY, load_all_enrichers
from flowsint_types import (
    ASN,
    CIDR,
    CryptoNFT,
    CryptoWallet,
    CryptoWalletTransaction,
    DNSRecord,
    Domain,
    Email,
    Individual,
    Ip,
    Organization,
    Phone,
    Phrase,
    Port,
    SocialAccount,
    Username,
    Website,
)
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import (
    enforce_sketch_access,
    get_current_user,
    require_sketch_access,
)
from app.api.schemas.flow import (
    FlowCreate,
    FlowExecutionRead,
    FlowRead,
    FlowSeedResult,
    FlowUpdate,
)

load_all_enrichers()


class FlowComputationRequest(BaseModel):
    nodes: List[FlowNode]
    edges: List[FlowEdge]
    inputType: Optional[str] = None


class FlowComputationResponse(BaseModel):
    flowBranches: List[FlowBranch]
    initialData: Any


class StepSimulationRequest(BaseModel):
    flowBranches: List[FlowBranch]
    currentStepIndex: int


class launchFlowPayload(BaseModel):
    node_ids: List[str]
    sketch_id: str


router = APIRouter()


def _flow_list_fields(flow) -> Dict[str, Any]:
    """Derive list-display fields from a flow's schema."""
    schema = flow.flow_schema or {}
    nodes = schema.get("nodes") or []
    input_type = None
    step_count = 0
    for node in nodes:
        data = node.get("data") or {}
        if data.get("type") == "type":
            input_type = (data.get("outputs") or {}).get("type") or data.get(
                "name"
            )
        elif data.get("type") in ("enricher", "condition"):
            step_count += 1
    if input_type is None and flow.category:
        input_type = flow.category[0]
    return {
        "input_type": input_type,
        "step_count": step_count,
        "seeded": bool(schema.get("seeded")),
    }


@router.get("", response_model=List[FlowRead])
def get_flows(
    category: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    service = create_flow_service(db)
    flows = service.get_all_flows(category, current_user.id)
    latest = create_flow_execution_service(db).latest_by_flow(
        [f.id for f in flows], current_user.id
    )
    enriched: List[Dict[str, Any]] = []
    for flow in flows:
        fields = _flow_list_fields(flow)
        enriched.append(
            {
                "id": flow.id,
                "name": flow.name,
                "description": flow.description,
                "category": flow.category,
                "flow_schema": flow.flow_schema,
                "max_step_inputs": flow.max_step_inputs,
                "effective_max_step_inputs": resolve_max_step_inputs(
                    flow.max_step_inputs
                ),
                "created_at": flow.created_at,
                "last_updated_at": flow.last_updated_at,
                "input_type": fields["input_type"],
                "step_count": fields["step_count"],
                "seeded": fields["seeded"],
                "last_execution": latest.get(str(flow.id)),
            }
        )
    return enriched


@router.post("/seed", response_model=List[FlowSeedResult])
def seed_flows(
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Create the seeded mechanical flows when missing (idempotent)."""
    service = create_flow_seed_service(db)
    try:
        return service.seed_flows()
    except ValueError as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/executions/{execution_id}", response_model=FlowExecutionRead)
def get_flow_execution(
    execution_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """One flow execution with per-step detail (polled live)."""
    service = create_flow_execution_service(db)
    try:
        return service.get_execution(execution_id, current_user.id)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Flow execution not found")
    except PermissionDeniedError:
        raise HTTPException(status_code=403, detail="Forbidden")


@router.get(
    "/sketch/{sketch_id}/executions", response_model=List[FlowExecutionRead]
)
def get_sketch_flow_executions(
    sketch_id: UUID,
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
    _sketch_access: Sketch = Depends(
        require_sketch_access(("read",))
    ),
):
    """Recent flow executions on one sketch."""
    service = create_flow_execution_service(db)
    try:
        return service.list_for_sketch(sketch_id, current_user.id, limit=limit)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Sketch not found")
    except PermissionDeniedError:
        raise HTTPException(status_code=403, detail="Forbidden")


@router.get("/{flow_id}/executions", response_model=List[FlowExecutionRead])
def get_flow_executions(
    flow_id: UUID,
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    """Recent executions of one flow visible to the user."""
    service = create_flow_execution_service(db)
    return service.list_for_flow(flow_id, current_user.id, limit=limit)


@router.get("/raw_materials")
async def get_material_list():
    enrichers = ENRICHER_REGISTRY.list_by_categories()
    enricher_categories = {
        category: [
            {
                "class_name": enricher.get("class_name"),
                "category": enricher.get("category"),
                "name": enricher.get("name"),
                "module": enricher.get("module"),
                "documentation": enricher.get("documentation"),
                "description": enricher.get("description"),
                "inputs": enricher.get("inputs"),
                "outputs": enricher.get("outputs"),
                "type": "enricher",
                "params": enricher.get("params"),
                "params_schema": enricher.get("params_schema"),
                "required_params": enricher.get("required_params"),
                "icon": enricher.get("icon"),
            }
            for enricher in enricher_list
        ]
        for category, enricher_list in enrichers.items()
    }

    object_inputs = [
        extract_input_schema_flow(Phrase),
        extract_input_schema_flow(Organization),
        extract_input_schema_flow(Individual),
        extract_input_schema_flow(Domain),
        extract_input_schema_flow(Website),
        extract_input_schema_flow(Ip),
        extract_input_schema_flow(DNSRecord),
        extract_input_schema_flow(Port),
        extract_input_schema_flow(Phone),
        extract_input_schema_flow(ASN),
        extract_input_schema_flow(CIDR),
        extract_input_schema_flow(Username),
        extract_input_schema_flow(SocialAccount),
        extract_input_schema_flow(Email),
        extract_input_schema_flow(CryptoWallet),
        extract_input_schema_flow(CryptoWalletTransaction),
        extract_input_schema_flow(CryptoNFT),
    ]

    flattened_enrichers = {"types": object_inputs}
    flattened_enrichers.update(enricher_categories)

    return {"items": flattened_enrichers}


@router.get("/input_type/{input_type}")
async def get_material_by_input_type(input_type: str):
    enrichers = ENRICHER_REGISTRY.list_by_input_type(input_type)
    return {"items": enrichers}


@router.post("/create", response_model=FlowRead, status_code=status.HTTP_201_CREATED)
def create_flow(
    payload: FlowCreate,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    service = create_flow_service(db)
    try:
        return service.create(
            name=payload.name,
            description=payload.description,
            category=payload.category,
            flow_schema=payload.flow_schema,
            max_step_inputs=payload.max_step_inputs,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/{flow_id}", response_model=FlowRead)
def get_flow_by_id(
    flow_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    service = create_flow_service(db)
    try:
        return service.get_by_id(flow_id)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Flow not found")


@router.put("/{flow_id}", response_model=FlowRead)
def update_flow(
    flow_id: UUID,
    payload: FlowUpdate,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    service = create_flow_service(db)
    try:
        return service.update(flow_id, payload.model_dump(exclude_unset=True))
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Flow not found")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/{flow_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_flow(
    flow_id: UUID,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    service = create_flow_service(db)
    try:
        service.delete(flow_id)
        return None
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Flow not found")


@router.post("/{flow_id}/launch")
async def launch_flow(
    flow_id: str,
    payload: launchFlowPayload,
    db: Session = Depends(get_db),
    current_user: Profile = Depends(get_current_user),
):
    service = create_flow_service(db)
    try:
        flow = service.get_by_id(UUID(flow_id))
        # Legacy flows get stable step IDs persisted on first
        # launch; invalid conditions fail the launch loudly
        # instead of running unconditioned.
        flow = service.normalize_for_launch(flow)
        condition_problems = validate_flow_conditions(flow.flow_schema)
        if condition_problems:
            raise HTTPException(
                status_code=400,
                detail="Invalid flow conditions: "
                + "; ".join(condition_problems),
            )
        enforce_sketch_access(
            db, current_user.id, UUID(payload.sketch_id), ("update",)
        )
        service.get_sketch_for_launch(payload.sketch_id, current_user.id)

        # Launch authorization parity with the chat tools: every
        # input target must pass the enrichment gate (authorized
        # subjects; identifiers authorized through their owner).
        # Downstream flow fan-out remains governed by each
        # enricher's internal person-verification.
        authorization = create_enrichment_authorization_service(db)
        authorization.authorize_launch(
            UUID(payload.sketch_id), current_user.id, payload.node_ids
        )

        # Retrieve entities from Neo4J by their element IDs
        type_registry = create_type_registry_service(db)
        resolver = type_registry.build_type_resolver(current_user.id)
        graph_service = create_graph_service(
            sketch_id=payload.sketch_id, type_resolver=resolver
        )
        entities = graph_service.get_nodes_by_ids_for_task(payload.node_ids)

        # Compute flow branches
        nodes = [FlowNode(**node) for node in flow.flow_schema["nodes"]]
        edges = [FlowEdge(**edge) for edge in flow.flow_schema["edges"]]

        entities = [
            entity.model_dump(mode="json", serialize_as_any=True) for entity in entities
        ]
        # Entity dumps carry no uuid; stamp the durable node
        # uuid so flow-step jobs record real targets and the
        # no-rerun guard can settle/skip pairs (Track H1).
        # get_nodes_by_ids preserves request order; its
        # GraphNode.id is unreliable, so map positionally.
        uuid_by_element = {
            node_id: n.uuid
            for node_id, n in zip(
                payload.node_ids,
                graph_service.get_nodes_by_ids(payload.node_ids),
            )
            if n.uuid
        }
        for entity, node_id in zip(entities, payload.node_ids):
            if uuid_by_element.get(node_id):
                entity["uuid"] = uuid_by_element[node_id]

        sample_value = (
            entities[0].get("nodeLabel", "sample_value")
            if len(entities)
            else "sample_value"
        )
        flow_branches = compute_flow_branches(sample_value, nodes, edges)
        serializable_branches = [branch.model_dump() for branch in flow_branches]

        # Create the execution record before dispatch so the UI
        # can open the execution view and poll it immediately.
        # The effective per-step input cap is snapshotted on
        # the execution and handed to the task so the run is
        # reproducible even if the flow is edited mid-flight.
        effective_cap = resolve_max_step_inputs(flow.max_step_inputs)
        target_labels = [
            str(entity.get("nodeLabel") or entity.get("uuid") or "")
            for entity in entities
        ]
        target_uuids = [
            str(entity.get("uuid") or node_id)
            for entity, node_id in zip(entities, payload.node_ids)
        ] or list(payload.node_ids)
        # Prefer durable uuids over element ids in the record.
        target_uuids = [
            uuid_by_element.get(u, u) for u in target_uuids
        ]
        execution_service = create_flow_execution_service(db)
        execution = execution_service.create_execution(
            flow=flow,
            sketch_id=UUID(payload.sketch_id),
            target_node_uuids=target_uuids,
            target_labels=[label for label in target_labels if label],
            created_by=current_user.id,
            max_step_inputs=effective_cap,
        )

        # No-rerun advisory (Track H1): steps whose pairs
        # already executed on the launch targets will be
        # skipped at execution with reason already_executed.
        # The launch itself proceeds — other steps may still
        # have never-executed work.
        executed_steps = []
        try:
            from flowsint_core.core.services.execution_guard import (
                executed_entries_for,
                load_ledger,
            )

            ledger, aliases, nodes = load_ledger(
                db, UUID(payload.sketch_id)
            )
            from flowsint_core.core.orchestrator import (
                enricher_name_from_node_id,
            )

            step_enrichers = []
            for branch in flow_branches:
                for step in branch.steps:
                    if getattr(step, "type", None) == "condition":
                        continue
                    name = (
                        enricher_name_from_node_id(step.nodeId)
                        if step.nodeId
                        else None
                    )
                    if name and name not in step_enrichers:
                        step_enrichers.append(name)
            for name in step_enrichers:
                for entry in executed_entries_for(
                    ledger, aliases, name, target_uuids, nodes
                ):
                    executed_steps.append(entry.refusal_payload())
        except Exception:
            # Advisory only: the orchestrator enforces the
            # guard fail-closed at execution time.
            executed_steps = []

        task = celery.send_task(
            "run_flow",
            args=[
                serializable_branches,
                entities,
                payload.sketch_id,
                str(current_user.id),
                str(flow.id),
                flow.name,
                str(execution.id),
                effective_cap,
            ],
        )
        execution_service.attach_task(execution.id, task.id)
        return {
            "id": task.id,
            "execution_id": str(execution.id),
            "executed_steps": executed_steps,
        }

    except HTTPException:
        raise
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except PermissionDeniedError as e:
        raise HTTPException(status_code=403, detail=str(e) or "Forbidden")
    except Exception as e:
        print(e)
        raise HTTPException(status_code=500, detail=f"Error launching flow: {str(e)}")


@router.post("/{flow_id}/compute", response_model=FlowComputationResponse)
def compute_flows(
    request: FlowComputationRequest, current_user: Profile = Depends(get_current_user)
):
    # Validate conditions and backfill step IDs in-memory so
    # the preview shows the same steps a launch would run.
    schema_preview = {
        "nodes": [node.model_dump() for node in request.nodes],
        "edges": [edge.model_dump() for edge in request.edges],
    }
    condition_problems = validate_flow_conditions(schema_preview)
    if condition_problems:
        raise HTTPException(
            status_code=400,
            detail="Invalid flow conditions: "
            + "; ".join(condition_problems),
        )
    ensure_step_ids(schema_preview)
    nodes = [FlowNode(**node) for node in schema_preview["nodes"]]
    initial_data = generate_sample_data(request.inputType or "string")
    flow_branches = compute_flow_branches(initial_data, nodes, request.edges)
    return FlowComputationResponse(flowBranches=flow_branches, initialData=initial_data)


def generate_sample_data(type_str: str) -> Any:
    type_str = type_str.lower() if type_str else "string"
    if type_str == "string":
        return "sample_text"
    elif type_str == "number":
        return 42
    elif type_str == "boolean":
        return True
    elif type_str == "array":
        return [1, 2, 3]
    elif type_str == "object":
        return {"key": "value"}
    elif type_str == "url":
        return "https://example.com"
    elif type_str == "email":
        return "user@example.com"
    elif type_str == "domain":
        return "example.com"
    elif type_str == "ip":
        return "192.168.1.1"
    else:
        return f"sample_{type_str}"


def compute_flow_branches(
    initial_value: Any, nodes: List[FlowNode], edges: List[FlowEdge]
) -> List[FlowBranch]:
    """Computes flow branches based on nodes and edges with proper DFS traversal"""
    input_nodes = [node for node in nodes if node.data.get("type") == "type"]

    if not input_nodes:
        return [
            FlowBranch(
                id="error",
                name="Error",
                steps=[
                    FlowStep(
                        nodeId="error",
                        inputs={},
                        params={},
                        type="error",
                        outputs={},
                        status="error",
                        branchId="error",
                        depth=0,
                    )
                ],
            )
        ]

    node_map = {node.id: node for node in nodes}
    branches = []
    branch_counter = 0
    enricher_outputs = {}

    def calculate_path_length(start_node: str, visited: set = None) -> int:
        if visited is None:
            visited = set()
        if start_node in visited:
            return float("inf")
        visited.add(start_node)
        out_edges = [edge for edge in edges if edge.source == start_node]
        if not out_edges:
            return 1
        min_length = float("inf")
        for edge in out_edges:
            length = calculate_path_length(edge.target, visited.copy())
            min_length = min(min_length, length)
        return 1 + min_length

    def get_outgoing_edges(node_id: str) -> List[FlowEdge]:
        out_edges = [edge for edge in edges if edge.source == node_id]
        return sorted(out_edges, key=lambda e: calculate_path_length(e.target))

    def create_step(
        node_id: str,
        branch_id: str,
        depth: int,
        input_data: Dict[str, Any],
        is_input_node: bool,
        outputs: Dict[str, Any],
        node_params: Optional[Dict[str, Any]] = None,
        node_data: Optional[Dict[str, Any]] = None,
    ) -> FlowStep:
        data = node_data or {}
        if is_input_node:
            step_type = "type"
        elif data.get("type") == "condition":
            step_type = "condition"
        else:
            step_type = "enricher"
        return FlowStep(
            nodeId=node_id,
            step_id=data.get("step_id"),
            label=data.get("label"),
            conditions=data.get("conditions"),
            params=node_params,
            inputs={} if is_input_node else input_data,
            outputs=outputs,
            type=step_type,
            status="pending",
            branchId=branch_id,
            depth=depth,
        )

    def explore_branch(
        current_node_id: str,
        branch_id: str,
        branch_name: str,
        depth: int,
        input_data: Dict[str, Any],
        path: List[str],
        branch_visited: set,
        steps: List[FlowStep],
        parent_outputs: Dict[str, Any] = None,
    ) -> None:
        nonlocal branch_counter

        if current_node_id in path:
            return

        current_node = node_map.get(current_node_id)
        if not current_node:
            return

        is_input_node = current_node.data.get("type") == "type"
        if is_input_node:
            outputs_array = current_node.data["outputs"].get("properties", [])
            first_output_name = (
                outputs_array[0].get("name", "output") if outputs_array else "output"
            )
            current_outputs = {first_output_name: initial_value}
        else:
            if current_node_id in enricher_outputs:
                current_outputs = enricher_outputs[current_node_id]
            else:
                current_outputs = process_node_data(current_node, input_data)
                enricher_outputs[current_node_id] = current_outputs

        node_params = current_node.data.get("params", {})
        is_condition_node = current_node.data.get("type") == "condition"

        current_step = create_step(
            current_node_id,
            branch_id,
            depth,
            input_data,
            is_input_node,
            current_outputs,
            node_params,
            current_node.data,
        )
        steps.append(current_step)
        path.append(current_node_id)
        branch_visited.add(current_node_id)

        out_edges = get_outgoing_edges(current_node_id)

        if not out_edges:
            branches.append(FlowBranch(id=branch_id, name=branch_name, steps=steps[:]))
        else:
            for i, edge in enumerate(out_edges):
                if edge.target in path:
                    continue

                output_key = edge.sourceHandle
                if not output_key and current_outputs:
                    output_key = list(current_outputs.keys())[0]

                output_value = current_outputs.get(output_key) if output_key else None
                if output_value is None and parent_outputs:
                    output_value = (
                        parent_outputs.get(output_key) if output_key else None
                    )

                next_input = {edge.targetHandle or "input": output_value}

                # Condition (If) nodes route per outgoing edge:
                # the edge's handle (pass/fail) stamps the
                # condition step copy this branch carries, so
                # the orchestrator sends each branch only its
                # track's inputs.
                routed_step = current_step
                if is_condition_node:
                    route = (
                        edge.sourceHandle
                        if edge.sourceHandle in ("pass", "fail")
                        else "pass"
                    )
                    routed_step = current_step.model_copy(
                        update={"route": route}
                    )

                if i == 0:
                    steps[-1] = routed_step
                    explore_branch(
                        edge.target,
                        branch_id,
                        branch_name,
                        depth + 1,
                        next_input,
                        path,
                        branch_visited,
                        steps,
                        current_outputs,
                    )
                    steps[-1] = current_step
                else:
                    branch_counter += 1
                    new_branch_id = f"{branch_id}-{branch_counter}"
                    if is_condition_node:
                        new_branch_name = (
                            f"{branch_name} ({routed_step.route} track)"
                        )
                    else:
                        new_branch_name = (
                            f"{branch_name} (Branch {branch_counter})"
                        )
                    new_steps = steps[: len(steps) - 1] + [routed_step]
                    new_branch_visited = branch_visited.copy()
                    explore_branch(
                        edge.target,
                        new_branch_id,
                        new_branch_name,
                        depth + 1,
                        next_input,
                        path[:],
                        new_branch_visited,
                        new_steps,
                        current_outputs,
                    )

        path.pop()
        steps.pop()

    for index, input_node in enumerate(input_nodes):
        branch_id = f"branch-{index}"
        branch_name = f"Flow {index + 1}" if len(input_nodes) > 1 else "Main Flow"
        explore_branch(
            input_node.id,
            branch_id,
            branch_name,
            0,
            {},
            [],
            set(),
            [],
            None,
        )

    branches.sort(key=lambda branch: len(branch.steps))
    return branches


def process_node_data(node: FlowNode, inputs: Dict[str, Any]) -> Dict[str, Any]:
    """Process node data based on node type and inputs"""
    outputs = {}
    output_types = node.data["outputs"].get("properties", [])

    for output in output_types:
        output_name = output.get("name", "output")
        class_name = node.data.get("class_name", "")

        if class_name in ["ReverseResolveEnricher", "ResolveEnricher"]:
            outputs[output_name] = (
                "192.168.1.1" if "ip" in output_name.lower() else "example.com"
            )
        elif class_name == "SubdomainEnricher":
            outputs[output_name] = f"sub.{inputs.get('input', 'example.com')}"
        elif class_name == "WhoisEnricher":
            outputs[output_name] = {
                "domain": inputs.get("input", "example.com"),
                "registrar": "Example Registrar",
                "creation_date": "2020-01-01",
            }
        elif class_name == "IpToInfosEnricher":
            outputs[output_name] = {
                "country": "France",
                "city": "Paris",
                "coordinates": {"lat": 48.8566, "lon": 2.3522},
            }
        elif class_name == "MaigretEnricher":
            outputs[output_name] = {
                "username": inputs.get("input", "user123"),
                "platforms": ["twitter", "github", "linkedin"],
            }
        elif class_name == "HoleheEnricher":
            outputs[output_name] = {
                "email": inputs.get("input", "user@example.com"),
                "exists": True,
                "platforms": ["gmail", "github"],
            }
        elif class_name == "SireneEnricher":
            outputs[output_name] = {
                "name": inputs.get("input", "Example Corp"),
                "siret": "12345678901234",
                "address": "1 Example Street",
            }
        else:
            outputs[output_name] = inputs.get("input") or f"flowed_{output_name}"

    return outputs
