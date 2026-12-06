"""Shared AI-facing metadata for custom enrichers.

The registry only exposes names, schemas, and short descriptions.  This module
adds the operational guidance the chat/analysis model needs to choose a tool:
required inputs, expected outputs, use cases, limitations, and rerun policy.
"""

from typing import Any, Dict, List, Optional


_ENRICHER_GUIDANCE: Dict[str, Dict[str, Any]] = {
    "individual_to_tps": {
        "purpose": "Search TruePeopleSearch for a verified person's phones, emails, addresses, relatives, and associates.",
        "requires": ["authorized primary_subject or family_member Individual", "full name", "best-known location when available", "seed anchors when available"],
        "returns": ["verified phones", "emails", "address history", "relatives", "associates", "identity-verification evidence"],
        "use_when": ["the subject has little or no contact/family/address data", "a verified cross-source identity sweep is needed", "masked or historical identifiers need follow-up"],
        "do_not_use_when": ["the node is restricted or not a family/primary subject", "the exact enricher/node pair has already executed", "the same result can be obtained from an existing verified record"],
        "rerun_policy": "Never rerun automatically. Only a failed job may be retried explicitly by the investigator.",
    },
    "individual_to_thatsthem": {
        "purpose": "Corroborate a person and discover masked/partial phones and emails, addresses, and family leads.",
        "requires": ["authorized Individual", "name", "city/state or known address history when available"],
        "returns": ["partial phones", "partial emails", "address history", "family/associate candidates", "verification evidence"],
        "use_when": ["TPS or another source has ambiguous partial identifiers", "a second independent people-search corroboration is needed"],
        "do_not_use_when": ["the pair already ran", "the target is restricted"],
        "rerun_policy": "Never rerun automatically. Only a failed job may be retried explicitly by the investigator.",
    },
    "individual_to_anywho": {
        "purpose": "Search AnyWho for a person's address history, phones, relatives, and public-record context.",
        "requires": ["authorized Individual", "name", "location is useful"],
        "returns": ["phones", "address history", "relatives", "online-presence leads", "verification evidence"],
        "use_when": ["a third people-search source is needed", "address and relative corroboration is missing"],
        "do_not_use_when": ["the pair already ran", "the target is restricted"],
        "rerun_policy": "Never rerun automatically. Only a failed job may be retried explicitly by the investigator.",
    },
    "individual_to_mycase": {
        "purpose": "Search Indiana MyCase court records for a verified person.",
        "requires": ["authorized Individual", "Indiana residence tie or known Indiana court geography"],
        "returns": ["CourtCase nodes", "filing and status dates", "parties", "dissolutions", "children-related docket signals"],
        "use_when": ["the person has an Indiana tie", "dated addresses, marriages, divorces, or court parties can deepen the timeline"],
        "do_not_use_when": ["the person has no Indiana tie", "the pair already ran"],
        "rerun_policy": "Never rerun automatically. Only a failed job may be retried explicitly by the investigator.",
    },
    "individual_to_dossier": {
        "purpose": "Build a deterministic sourced dossier from all data already present in the sketch.",
        "requires": ["authorized Individual", "an existing sketch graph with the subject anchor"],
        "returns": ["Markdown Document", "identity/contact/address/family/account/court/document sections", "source provenance", "open questions"],
        "use_when": ["the investigator asks for a dossier", "a complete graph synthesis is needed after collection"],
        "do_not_use_when": ["the pair already ran", "external collection is required instead of synthesis"],
        "rerun_policy": "Never rerun automatically. Only a failed job may be retried explicitly by the investigator.",
    },
    "individual_to_flm_summary": {
        "purpose": "Use the local LLM once to write a detailed investigator-facing dossier and hypotheses from the complete sketch graph.",
        "requires": ["authorized Individual", "existing graph facts", "investigator initiation of the dossier action"],
        "returns": ["Markdown analysis document", "verified-fact sections", "hypotheses with confidence and evidence", "contradictions", "open OSINT lanes"],
        "use_when": ["the investigator explicitly asks for an AI-written dossier", "the graph is rich enough to synthesize connections and hypotheses"],
        "do_not_use_when": ["the pair already ran", "the request is only to collect more source data", "the assistant has not been explicitly asked to create the dossier"],
        "rerun_policy": "This is a user-initiated LLM dossier action. It must never be auto-launched or rerun from an enrichment recommendation.",
    },
}


DEFAULT_GUIDANCE = {
    "purpose": "Run the registered enricher on the supplied graph entity.",
    "requires": ["entity of the enricher's declared input type", "any source credentials declared by the enricher"],
    "returns": ["source-provenance nodes or documents described by the enricher output schema"],
    "use_when": ["the graph lacks facts this mechanism is designed to collect", "the investigator's goal matches the tool purpose"],
    "do_not_use_when": ["the exact enricher/node pair already ran", "the target is outside the enrichment authorization gate"],
    "rerun_policy": "Never rerun automatically. Only a failed job may be retried explicitly by the investigator.",
}


def ai_guidance_for(enricher_name: str) -> Dict[str, Any]:
    """Return a JSON-safe guidance block for one enricher name."""
    guidance = dict(_ENRICHER_GUIDANCE.get(enricher_name, DEFAULT_GUIDANCE))
    guidance["name"] = enricher_name
    return guidance


def enrichers_for_chat(registry_entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Attach full operational guidance to registry entries used by chat."""
    result: List[Dict[str, Any]] = []
    for entry in registry_entries:
        name = str(entry.get("name") or "")
        enriched = dict(entry)
        guidance = ai_guidance_for(name)
        enriched["ai_guidance"] = guidance
        enriched["purpose"] = guidance["purpose"]
        enriched["requires"] = guidance["requires"]
        enriched["returns"] = guidance["returns"]
        enriched["use_when"] = guidance["use_when"]
        enriched["do_not_use_when"] = guidance["do_not_use_when"]
        enriched["rerun_policy"] = guidance["rerun_policy"]
        result.append(enriched)
    return result
