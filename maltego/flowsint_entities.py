#!/usr/bin/env python3
"""Maltego custom entities ported from the flowsint-types package.

Source model: ``flowsint-types/src/flowsint_types`` on the Kali box
(47 Pydantic entity types, auto-registered in ``TYPE_REGISTRY``).
Only the six types the transforms actually produce are
ported here:

- ``Individual`` — a person, with name, place of residence and age as
  first-class fields (the standard ``maltego.Person`` has no location
  or age property, so a name-only search was the silent default).
- ``Location`` — a physical address. All fields optional: TPS data is
  often partial, unlike flowsint's ``Location`` which requires street,
  city, country and ZIP.
- ``Phone`` — a phone number with type and carrier.
- ``Email`` — an email address.
- ``FamilyRelationship`` — an evidence-backed relationship candidate
  between two individuals (``person_a - relationship - person_b``),
  with a lifecycle status (``candidate`` by default).
- ``CourtCase`` — an Indiana MyCase court case, with case number as
  its value and status, court, filing date, case type, parties,
  charges and detail URL as properties.

Design notes:

- The Maltego entities are a focused subset of the flowsint fields:
  only the fields the TPS lookup reads as input or fills as output,
  plus provenance. The full flowsint ``Individual`` has ~70 fields;
  most have no producer in this transform and are left out.
- Maltego entities are flat property bags, so nested flowsint objects
  (``Individual.current_address``, ``phone_numbers`` lists) are
  flattened: the address becomes a linked ``Location`` entity, phones
  and emails become linked ``Phone``/``Email`` entities.
- Provenance comes from the flowsint base class (``source``,
  ``source_url``, ``review_status``, ``evidence``) plus Admiralty Code
  confidence (source reliability A-F, information credibility 1-6),
  per the Nov 18 redesign decision that replaced the 0-1 confidence
  score + tier. The transform leaves the Admiralty fields unset: the
  investigator assesses them during review.
- ``FamilyRelationship`` is registered so it exists in Maltego for
  future transforms, but the TPS transform does not emit it as a node:
  the relationship is already expressed by the link label on the
  related ``Individual`` node plus its ``tps.relationship`` property,
  and a second node per relative would duplicate it without adding
  information (same source, same candidate status for every TPS
  relationship). The relationship fields are mirrored on the
  ``Individual`` node.
"""

from maltego.model.entity import MaltegoEntity, MaltegoEntityConfig
from maltego.model.entity.property import MaltegoEntityProperty as MEF
from maltego.model.types import MATCHING_RULE_LOOSE, MATCHING_RULE_STRICT
from maltego.server import register_entity


class FlowsintEntity(MaltegoEntity):
    """Base for the flowsint entities: shared provenance properties.

    Not registered on its own (no ``@register_entity``): it only
    supplies the common properties the five concrete types inherit.
    """

    TYPE_NAME = "flowsint.Base"

    Config = MaltegoEntityConfig(
        display_name="Flowsint Entity",
        description="Base for flowsint entities (not registered on its own).",
        category="Flowsint",
    )

    source: str = MEF(
        name="flowsint.source",
        display_name="Source",
        description="Tool or source that produced the finding",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    source_url: str = MEF(
        name="flowsint.source_url",
        display_name="Source URL",
        description="URL supporting the finding",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    review_status: str = MEF(
        name="flowsint.review_status",
        display_name="Review status",
        description="Human review status: unreviewed, candidate, confirmed, rejected, or needs_review",
        value="unreviewed",
        matching_rule=MATCHING_RULE_STRICT,
    )
    admiralty_source: str = MEF(
        name="flowsint.admiralty_source",
        display_name="Admiralty source reliability (A-F)",
        description="Admiralty Code source reliability, A (completely reliable) to F (cannot be judged). Assessed by the investigator.",
        matching_rule=MATCHING_RULE_STRICT,
    )
    admiralty_info: str = MEF(
        name="flowsint.admiralty_info",
        display_name="Admiralty info credibility (1-6)",
        description="Admiralty Code information credibility, 1 (confirmed) to 6 (cannot be judged). Assessed by the investigator.",
        matching_rule=MATCHING_RULE_STRICT,
    )
    evidence: str = MEF(
        name="flowsint.evidence",
        display_name="Evidence",
        description="Supporting excerpt or rationale",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    llm_model: str = MEF(
        name="llm.model",
        display_name="LLM model",
        description="Local LLM that produced an enrichment on this node (e.g. qwen3-it:4b).",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    llm_prompt_version: str = MEF(
        name="llm.prompt_version",
        display_name="LLM prompt version",
        description="Version of the prompt that produced an LLM enrichment on this node.",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    llm_enriched_at: str = MEF(
        name="llm.enriched_at",
        display_name="LLM enriched at",
        description="UTC timestamp of the LLM enrichment on this node.",
        matching_rule=MATCHING_RULE_LOOSE,
    )


@register_entity
class Individual(FlowsintEntity):
    """A person (flowsint Individual).

    Input for the TPS Individual Search transform: fill in Full Name,
    Place of Residence and Age in Maltego and the lookup is
    location- and age-filtered. Output candidates and relatives carry
    their TPS-derived city/state, score and selection flag.
    """

    TYPE_NAME = "flowsint.Individual"

    Config = MaltegoEntityConfig(
        value_property="individual.full_name",
        display_property="individual.full_name",
        display_name="Individual",
        display_name_plural="Individuals",
        description="A person (flowsint Individual) with name, place of residence and age as first-class fields.",
        category="Flowsint",
        icon_resource="Person",
    )

    full_name: str = MEF(
        name="individual.full_name",
        display_name="Full Name",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    first_name: str = MEF(
        name="individual.first_name",
        display_name="First Name",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    last_name: str = MEF(
        name="individual.last_name",
        display_name="Last Name",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    middle_name: str = MEF(
        name="individual.middle_name",
        display_name="Middle Name",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    aliases: str = MEF(
        name="individual.aliases",
        display_name="Aliases",
        description="Alternate names from TPS (JSON-LD alternateName), joined with '; '. The full legal name (with middle name) often appears here when the detail page shows only first + last.",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    age: int = MEF(
        name="individual.age",
        display_name="Age",
        description="Current age. The strongest selection signal: an exact age match scores +500 and non-matching ages are excluded.",
        matching_rule=MATCHING_RULE_STRICT,
    )
    birth_date: str = MEF(
        name="individual.birth_date",
        display_name="Date of Birth",
        matching_rule=MATCHING_RULE_STRICT,
    )
    place_of_residence: str = MEF(
        name="individual.place_of_residence",
        display_name="Place of Residence",
        description="Current place of residence (city/state/country), e.g. 'Terre Haute, IN'. Used as the TPS citystatezip filter.",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    city: str = MEF(
        name="individual.city",
        display_name="Current City",
        description="Candidate's current city, from TPS.",
        matching_rule=MATCHING_RULE_STRICT,
    )
    state: str = MEF(
        name="individual.state",
        display_name="Current State",
        description="Candidate's current state, from TPS.",
        matching_rule=MATCHING_RULE_STRICT,
    )
    gender: str = MEF(
        name="individual.gender",
        display_name="Gender",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    marital_status: str = MEF(
        name="individual.marital_status",
        display_name="Marital Status",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    spouse_name: str = MEF(
        name="individual.spouse_name",
        display_name="Spouse Name",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    occupation: str = MEF(
        name="individual.occupation",
        display_name="Occupation",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    employer: str = MEF(
        name="individual.employer",
        display_name="Employer",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    tps_score: str = MEF(
        name="tps.score",
        display_name="TPS Score",
        description="Deterministic relevance score from tps.py (name + location + age points).",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    tps_score_reasons: str = MEF(
        name="tps.score_reasons",
        display_name="Score reasons",
        description="Why the score was assigned, e.g. 'current location matches query +40'.",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    tps_match: str = MEF(
        name="tps.match",
        display_name="Selected",
        description="'true' if this candidate was selected as the best match (its detail page supplies the fan-out).",
        matching_rule=MATCHING_RULE_STRICT,
    )
    tps_detail_url: str = MEF(
        name="tps.detail_url",
        display_name="TPS Detail URL",
        matching_rule=MATCHING_RULE_STRICT,
    )
    tps_relationship: str = MEF(
        name="tps.relationship",
        display_name="Relationship",
        description="'relative' or 'associate' when this Individual was emitted as a related person.",
        matching_rule=MATCHING_RULE_STRICT,
    )
    mycase_party_type: str = MEF(
        name="mycase.party_type",
        display_name="MyCase Party Type",
        description="Party role in an Indiana MyCase case, e.g. Defendant, Plaintiff, Petitioner, Respondent.",
        matching_rule=MATCHING_RULE_STRICT,
    )
    mycase_case_number: str = MEF(
        name="mycase.case_number",
        display_name="MyCase Case Number",
        description="Indiana MyCase case number this person is a party to.",
        matching_rule=MATCHING_RULE_STRICT,
    )
    mlpl_relationship: str = MEF(
        name="mlpl.relationship",
        display_name="Marriage Relationship",
        description="'spouse' when this Individual was emitted as a marriage-license applicant.",
        matching_rule=MATCHING_RULE_STRICT,
    )
    mlpl_marriage_date: str = MEF(
        name="mlpl.marriage_date",
        display_name="Marriage Date",
        description="Marriage date from the Indiana Marriage License Public Lookup (MLPL).",
        matching_rule=MATCHING_RULE_STRICT,
    )
    mlpl_county: str = MEF(
        name="mlpl.county",
        display_name="Marriage County",
        description="Indiana county that issued the marriage license (MLPL).",
        matching_rule=MATCHING_RULE_STRICT,
    )
    mlpl_license_id: str = MEF(
        name="mlpl.license_id",
        display_name="Marriage License ID",
        description="MLPL license record ID (detail page: /mlpl/Search/Detail?LicenseID=<id>).",
        matching_rule=MATCHING_RULE_STRICT,
    )
    mlpl_detail_url: str = MEF(
        name="mlpl.detail_url",
        display_name="MLPL Detail URL",
        matching_rule=MATCHING_RULE_STRICT,
    )
    mlpl_license_number: str = MEF(
        name="mlpl.license_number",
        display_name="Marriage License No.",
        description="Marriage license number from the MLPL detail page (often UNAVAILABLE).",
        matching_rule=MATCHING_RULE_STRICT,
    )
    mlpl_officiant: str = MEF(
        name="mlpl.officiant",
        display_name="Marriage Officiant",
        description="Officiant name/title from the MLPL detail page, when recorded.",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    mlpl_book: str = MEF(
        name="mlpl.book",
        display_name="Marriage Book",
        description="Marriage license book from the MLPL detail page (often blank).",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    mlpl_page: str = MEF(
        name="mlpl.page",
        display_name="Marriage Page",
        description="Marriage license page from the MLPL detail page (often blank).",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    mycase_warrants: int = MEF(
        name="mycase.warrants",
        display_name="MyCase Active Warrants",
        description="Active warrant count on this party in an Indiana MyCase case (0 when none).",
        matching_rule=MATCHING_RULE_STRICT,
    )
    mycase_attorneys: str = MEF(
        name="mycase.attorneys",
        display_name="MyCase Attorneys",
        description="Attorneys listed for this party in an Indiana MyCase case, joined with '; '.",
        matching_rule=MATCHING_RULE_LOOSE,
    )


@register_entity
class Location(FlowsintEntity):
    """A physical address (flowsint Location).

    All fields optional: TPS data is often partial (no ZIP, no street),
    unlike flowsint's Location which requires street, city, country
    and ZIP. The value is the formatted address string.
    """

    TYPE_NAME = "flowsint.Location"

    Config = MaltegoEntityConfig(
        value_property="location.full",
        display_property="location.full",
        display_name="Location",
        display_name_plural="Locations",
        description="A physical address (flowsint Location). All fields optional — TPS data is often partial.",
        category="Flowsint",
        icon_resource="Location",
    )

    full: str = MEF(
        name="location.full",
        display_name="Full Address",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    street: str = MEF(
        name="location.street",
        display_name="Street",
        matching_rule=MATCHING_RULE_STRICT,
    )
    city: str = MEF(
        name="location.city",
        display_name="City",
        matching_rule=MATCHING_RULE_STRICT,
    )
    state: str = MEF(
        name="location.state",
        display_name="State",
        matching_rule=MATCHING_RULE_STRICT,
    )
    zip_code: str = MEF(
        name="location.zip",
        display_name="ZIP",
        matching_rule=MATCHING_RULE_STRICT,
    )
    county: str = MEF(
        name="location.county",
        display_name="County",
        matching_rule=MATCHING_RULE_STRICT,
    )
    country: str = MEF(
        name="location.country",
        display_name="Country",
        matching_rule=MATCHING_RULE_STRICT,
    )
    reported_period: str = MEF(
        name="tps.reported_period",
        display_name="Reported period",
        description="When TPS reports the person lived at a previous address.",
        matching_rule=MATCHING_RULE_LOOSE,
    )


@register_entity
class Phone(FlowsintEntity):
    """A phone number (flowsint Phone)."""

    TYPE_NAME = "flowsint.Phone"

    Config = MaltegoEntityConfig(
        value_property="phone.number",
        display_property="phone.number",
        display_name="Phone",
        display_name_plural="Phones",
        description="A phone number (flowsint Phone) with type and carrier.",
        category="Flowsint",
        icon_resource="PhoneNumber",
    )

    number: str = MEF(
        name="phone.number",
        display_name="Phone Number",
        matching_rule=MATCHING_RULE_STRICT,
    )
    type: str = MEF(
        name="phone.type",
        display_name="Type",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    carrier: str = MEF(
        name="phone.carrier",
        display_name="Carrier",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    possible_primary: str = MEF(
        name="tps.possible_primary",
        display_name="Possible primary",
        matching_rule=MATCHING_RULE_STRICT,
    )
    last_reported: str = MEF(
        name="tps.last_reported",
        display_name="Last reported",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    detail_url: str = MEF(
        name="tps.detail_url",
        display_name="TPS Detail URL",
        matching_rule=MATCHING_RULE_STRICT,
    )


@register_entity
class Email(FlowsintEntity):
    """An email address (flowsint Email)."""

    TYPE_NAME = "flowsint.Email"

    Config = MaltegoEntityConfig(
        value_property="email.address",
        display_property="email.address",
        display_name="Email",
        display_name_plural="Emails",
        description="An email address (flowsint Email).",
        category="Flowsint",
        icon_resource="Email",
    )

    address: str = MEF(
        name="email.address",
        display_name="Email Address",
        matching_rule=MATCHING_RULE_STRICT,
    )


@register_entity
class FamilyRelationship(FlowsintEntity):
    """An evidence-backed relationship candidate between two individuals.

    Mirrors flowsint's FamilyRelationship: ``person_a - relationship -
    person_b`` with a lifecycle status (``candidate`` by default, then
    confirmed/rejected by the investigator). Registered so it exists
    in Maltego for future transforms; the TPS transform records the
    relationship on the related Individual node (link label +
    ``tps.relationship``) rather than emitting a second node per
    relative — see the module docstring.
    """

    TYPE_NAME = "flowsint.FamilyRelationship"

    Config = MaltegoEntityConfig(
        value_property="family_relationship.label",
        display_property="family_relationship.label",
        display_name="Family Relationship",
        display_name_plural="Family Relationships",
        description="An evidence-backed relationship candidate between two individuals (flowsint FamilyRelationship).",
        category="Flowsint",
        icon_resource="stix_two_relationship",
    )

    label: str = MEF(
        name="family_relationship.label",
        display_name="Relationship",
        description="Computed label: 'person A - relationship - person B'.",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    person_a: str = MEF(
        name="family_relationship.person_a",
        display_name="Person A",
        matching_rule=MATCHING_RULE_STRICT,
    )
    person_b: str = MEF(
        name="family_relationship.person_b",
        display_name="Person B",
        matching_rule=MATCHING_RULE_STRICT,
    )
    relationship: str = MEF(
        name="family_relationship.relationship",
        display_name="Relationship Type",
        description="Relationship type or candidate, e.g. 'relative' or 'associate'.",
        matching_rule=MATCHING_RULE_STRICT,
    )
    status: str = MEF(
        name="family_relationship.status",
        display_name="Status",
        description="Lifecycle status: candidate, confirmed, or rejected.",
        value="candidate",
        matching_rule=MATCHING_RULE_STRICT,
    )
    confidence_basis: str = MEF(
        name="family_relationship.confidence_basis",
        display_name="Confidence Basis",
        description="Why the confidence score was assigned.",
        matching_rule=MATCHING_RULE_LOOSE,
    )


@register_entity
class CourtCase(FlowsintEntity):
    """A legal court case (flowsint CourtCase).

    Input for nothing yet; output of the Indiana MyCase Search
    transform: one node per case, with the official case number as
    its value. Parties are emitted as linked Individual nodes (with
    ``mycase.party_type`` and ``mycase.case_number`` set); charges
    are a joined string property here.
    """

    TYPE_NAME = "flowsint.CourtCase"

    Config = MaltegoEntityConfig(
        value_property="court_case.case_number",
        display_property="court_case.case_number",
        display_name="Court Case",
        display_name_plural="Court Cases",
        description="A legal court case (flowsint CourtCase), e.g. an Indiana MyCase record.",
        category="Flowsint",
        icon_resource="Document",
    )

    case_number: str = MEF(
        name="court_case.case_number",
        display_name="Case Number",
        description="The official case number (primary identifier).",
        matching_rule=MATCHING_RULE_STRICT,
    )
    status: str = MEF(
        name="court_case.status",
        display_name="Status",
        description="Status of the case (e.g. Open, Closed, Decided).",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    court: str = MEF(
        name="court_case.court",
        display_name="Court",
        description="The court where the case was filed.",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    filing_date: str = MEF(
        name="court_case.filing_date",
        display_name="Filing Date",
        description="Date the case was filed.",
        matching_rule=MATCHING_RULE_STRICT,
    )
    case_type: str = MEF(
        name="court_case.case_type",
        display_name="Case Type",
        description="Type of case (e.g. Criminal, Civil, Family, Dissolution).",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    parties: str = MEF(
        name="court_case.parties",
        display_name="Parties",
        description="Parties involved in the case, joined with '; '.",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    charges: str = MEF(
        name="court_case.charges",
        display_name="Charges",
        description="Charges or complaints, joined with '; '.",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    url: str = MEF(
        name="court_case.url",
        display_name="URL",
        description="Link to the case online (MyCase detail page).",
        matching_rule=MATCHING_RULE_STRICT,
    )
    mycase_style: str = MEF(
        name="mycase.style",
        display_name="Case Style",
        description="Case style/title from MyCase, e.g. 'State V Matthew L Conder'.",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    mycase_status_date: str = MEF(
        name="mycase.status_date",
        display_name="Status Date",
        description="Date the case status last changed (MyCase CaseStatusDate).",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    mycase_subtype: str = MEF(
        name="mycase.subtype",
        display_name="Case Subtype",
        description="Case subtype from MyCase (CaseSubType).",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    mycase_county_code: str = MEF(
        name="mycase.county_code",
        display_name="County Code",
        description="MyCase county code for the case.",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    mycase_cross_refs: str = MEF(
        name="mycase.cross_refs",
        display_name="Cross References",
        description="Cross-reference numbers for the case (e.g. Legacy System Number), joined with '; '.",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    mycase_docket_events: int = MEF(
        name="mycase.docket_events",
        display_name="Docket Events",
        description="Number of chronological docket events (the full docket text is the node note).",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    mycase_documents: str = MEF(
        name="mycase.documents",
        display_name="Case Documents",
        description="Documents attached to docket events (name, pages, effective date), joined with '; '. Public MyCase users cannot download the PDFs (CanDown is false), so only the metadata is recorded.",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    mycase_docket_summary: str = MEF(
        name="mycase.docket_summary",
        display_name="Docket Summary (LLM)",
        description="LLM-generated summary of the docket (candidate data for investigator review).",
        matching_rule=MATCHING_RULE_LOOSE,
    )
    mycase_json_file: str = MEF(
        name="mycase.json_file",
        display_name="Full Case JSON",
        description="Path on the Kali transform host to the full structured case JSON (all events, parties, charges, documents, cross-references).",
        matching_rule=MATCHING_RULE_LOOSE,
    )
