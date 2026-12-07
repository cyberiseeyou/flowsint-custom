"""
Service layer for flowsint-core.

This module provides business logic services that encapsulate database operations
and domain logic, enabling cleaner route handlers and better testability.
"""

from .analysis_service import AnalysisService, create_analysis_service
from .analysis_generation import generate_analysis
from .dossier_service import DossierService, create_dossier_service
from .dossier_generation import generate_llm_dossier
from .auth_service import AuthService, create_auth_service
from .base import BaseService
from .chat_service import ChatService, create_chat_service
from .collection_base import SketchScopedService
from .collection_service import CollectionService, create_collection_service
from .collection_suggestion_service import (
    CollectionSuggestionService,
    create_collection_suggestion_service,
)
from .evidence_service import EvidenceService, create_evidence_service
from .audit_service import AuditService, create_audit_service
from .enrichment_job_service import (
    EnrichmentJobService,
    create_enrichment_job_service,
)
from .merge_candidate_service import (
    MergeCandidateService,
    create_merge_candidate_service,
)
from .merge_execution_service import (
    MergeExecutionService,
    create_merge_execution_service,
)
from .observation_service import ObservationService, create_observation_service
from .obsidian_export_service import (
    ObsidianExportService,
    create_obsidian_export_service,
)
from .review_service import ReviewService, create_review_service
from .subject_service import SubjectService, create_subject_service
from .relationship_classification_service import (
    RelationshipClassificationService,
    create_relationship_classification_service,
)
from .custom_type_service import CustomTypeService, create_custom_type_service
from .enricher_service import EnricherService, create_enricher_service
from .enrichment_authorization import (
    EnrichmentAuthorizationService,
    create_enrichment_authorization_service,
)
from .enricher_template_service import (
    EnricherTemplateService,
    create_enricher_template_service,
)
from .exceptions import (
    AuthenticationError,
    ConflictError,
    DatabaseError,
    NotFoundError,
    PermissionDeniedError,
    ServiceError,
    ValidationError,
)
from .flow_service import FlowService, create_flow_service
from .flow_execution_service import (
    FlowExecutionService,
    FlowStepRecorder,
    create_flow_execution_service,
)
from .enricher_catalog_service import (
    EnricherCatalogService,
    create_enricher_catalog_service,
)
from .flow_seed_service import FlowSeedService, create_flow_seed_service
from .investigation_service import InvestigationService, create_investigation_service
from .key_service import create_key_service, keyService
from .log_service import LogService, create_log_service
from .activity_service import (
    ActivityService,
    create_activity_service,
    record_activity,
)
from .sketch_commands_service import (
    SketchCommandsService,
    create_sketch_commands_service,
)
from .exclusion_service import (
    ExclusionService,
    active_exclusion_fingerprints,
    create_exclusion_service,
)
from .lineage_service import LineageService, create_lineage_service
from .provenance_service import ProvenanceService, create_provenance_service
from .timeline_service import TimelineService, create_timeline_service
from .search_service import GlobalSearchService, create_global_search_service
from .undo_service import UndoService, create_undo_service
from .scan_service import ScanService, create_scan_service
from .sketch_service import SketchService, create_sketch_service
from .template_generator_service import (
    TemplateGeneratorService,
    create_template_generator_service,
)
from .type_registry_service import (
    TypeRegistryService,
    create_type_registry_service,
    local_type_resolver,
)
from .vault_service import VaultService, create_vault_service

__all__ = [
    # Exceptions
    "ServiceError",
    "NotFoundError",
    "PermissionDeniedError",
    "ValidationError",
    "DatabaseError",
    "AuthenticationError",
    "ConflictError",
    # Base
    "BaseService",
    # Services - Phase 1
    "AuthService",
    "create_auth_service",
    "keyService",
    "create_key_service",
    # Services - Phase 2
    "InvestigationService",
    "create_investigation_service",
    "SketchService",
    "create_sketch_service",
    # Services - Phase 3
    "AnalysisService",
    "create_analysis_service",
    "generate_analysis",
    "DossierService",
    "create_dossier_service",
    "generate_llm_dossier",
    "ChatService",
    "create_chat_service",
    "ScanService",
    "create_scan_service",
    "LogService",
    "create_log_service",
    "ActivityService",
    "create_activity_service",
    "SketchCommandsService",
    "create_sketch_commands_service",
    "record_activity",
    "ObsidianExportService",
    "create_obsidian_export_service",
    # Services - Phase 4
    "FlowService",
    "create_flow_service",
    "FlowExecutionService",
    "FlowStepRecorder",
    "create_flow_execution_service",
    "EnricherCatalogService",
    "create_enricher_catalog_service",
    "FlowSeedService",
    "create_flow_seed_service",
    "CustomTypeService",
    "create_custom_type_service",
    "TypeRegistryService",
    "create_type_registry_service",
    "local_type_resolver",
    "EnricherService",
    "create_enricher_service",
    "EnrichmentAuthorizationService",
    "create_enrichment_authorization_service",
    "EnricherTemplateService",
    "create_enricher_template_service",
    "TemplateGeneratorService",
    "create_template_generator_service",
    # Advanced Collections - Phase 2
    "SketchScopedService",
    "CollectionService",
    "create_collection_service",
    "CollectionSuggestionService",
    "create_collection_suggestion_service",
    "EvidenceService",
    "create_evidence_service",
    "RelationshipClassificationService",
    "create_relationship_classification_service",
    # Investigation records (review Phase 2/4)
    "AuditService",
    "create_audit_service",
    "EnrichmentJobService",
    "create_enrichment_job_service",
    "MergeCandidateService",
    "create_merge_candidate_service",
    "MergeExecutionService",
    "create_merge_execution_service",
    "ObservationService",
    "create_observation_service",
    "ReviewService",
    "create_review_service",
    "SubjectService",
    "create_subject_service",
    "ProvenanceService",
    "create_provenance_service",
    "TimelineService",
    "create_timeline_service",
    "GlobalSearchService",
    "create_global_search_service",
    "UndoService",
    "create_undo_service",
    # Vault
    "VaultService",
    "create_vault_service",
]
