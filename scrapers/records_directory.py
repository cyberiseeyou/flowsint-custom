"""Public records directory router (T124) — static official-source map.

A meta-tool: given a jurisdiction and record type, return the
official source routes an investigator should use (court portals,
business registries, property/assessor systems, licensing boards,
vital records), with access and cost notes. Directory data is
static and curated; the underlying agency records may charge
fees, which each entry states plainly.

Coverage: US federal sources, Indiana (Mat's home jurisdiction,
with Vigo County specifics), and generic state-level routes via
Search Systems / BRB Publications directories for other states.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

# Each entry: jurisdiction, record_type, source, url, access, cost.
DIRECTORY: List[Dict[str, str]] = [
    # ---- Indiana ----
    {"jurisdiction": "IN", "record_type": "court", "source": "Indiana MyCase (Odyssey)", "url": "https://public.courts.in.gov/mycase/", "access": "Free name/case search; party and docket detail public", "cost": "Free"},
    {"jurisdiction": "IN", "record_type": "court", "source": "Indiana Courts docket (appellate)", "url": "https://public.courts.in.gov/docket/", "access": "Free appellate docket search", "cost": "Free"},
    {"jurisdiction": "IN", "record_type": "business", "source": "Indiana Secretary of State Business Search", "url": "https://bsd.sos.in.gov/publicbusinesssearch", "access": "Free entity search; registered agent and filing history", "cost": "Free search; copies may fee"},
    {"jurisdiction": "IN", "record_type": "property", "source": "Vigo County Assessor / Beacon Schneider", "url": "https://beacon.schneidercorp.com/Application.aspx?AppID=1121", "access": "Parcel search by owner/address; valuation and ownership", "cost": "Free basic"},
    {"jurisdiction": "IN", "record_type": "property", "source": "Indiana county assessor directory (DLGF)", "url": "https://www.in.gov/dlgf/contact-us/county-assessors/", "access": "Route to each county's assessor/GIS parcel system", "cost": "Free"},
    {"jurisdiction": "IN", "record_type": "marriage", "source": "Indiana marriage license records (county clerks)", "url": "https://www.in.gov/courts/selfservice/marriage-licenses/", "access": "Licenses issued by county clerk; Vigo County Clerk for Terre Haute", "cost": "Copy fees vary"},
    {"jurisdiction": "IN", "record_type": "vital", "source": "Indiana Dept. of Health vital records", "url": "https://www.in.gov/health/vital-records/", "access": "Birth/death certificates restricted to eligible requesters", "cost": "Certificate fees apply"},
    {"jurisdiction": "IN", "record_type": "licensing", "source": "Indiana Professional Licensing Agency (PLA) license lookup", "url": "https://mylicense.in.gov/everification/", "access": "Free license verification incl. private investigator licenses", "cost": "Free"},
    {"jurisdiction": "IN", "record_type": "offender", "source": "Indiana DOC offender search", "url": "https://offender.idoc.in.gov/", "access": "Free incarcerated-offender lookup", "cost": "Free"},
    {"jurisdiction": "IN", "record_type": "sex_offender", "source": "Indiana Sex and Violent Offender Registry", "url": "https://www.icrimewatch.net/indiana.php", "access": "Free registry search by name/address", "cost": "Free"},
    {"jurisdiction": "IN", "record_type": "ucc", "source": "Indiana UCC search (Secretary of State)", "url": "https://bsd.sos.in.gov/publicbusinesssearch", "access": "UCC filings via business search portal", "cost": "Free search"},
    {"jurisdiction": "IN", "record_type": "tax", "source": "Indiana Dept. of Revenue tax warrant search", "url": "https://www.in.gov/dor/", "access": "Tax warrants filed in county courts; search via MyCase", "cost": "Free"},
    # ---- Federal ----
    {"jurisdiction": "US", "record_type": "court", "source": "PACER (federal court records)", "url": "https://pacer.uscourts.gov/", "access": "Account required; per-page fees (excluded by no-registration rule — listed for routing only)", "cost": "Registration + fees"},
    {"jurisdiction": "US", "record_type": "court", "source": "CourtListener / RECAP (free PACER mirror)", "url": "https://www.courtlistener.com/", "access": "Free search of RECAP-archived federal filings", "cost": "Free"},
    {"jurisdiction": "US", "record_type": "bankruptcy", "source": "CourtListener bankruptcy search", "url": "https://www.courtlistener.com/", "access": "Free RECAP bankruptcy filings", "cost": "Free"},
    {"jurisdiction": "US", "record_type": "business", "source": "SEC EDGAR company filings", "url": "https://www.sec.gov/edgar/search/", "access": "Free full-text filing search", "cost": "Free"},
    {"jurisdiction": "US", "record_type": "property", "source": "BLM General Land Office records", "url": "https://glorecords.blm.gov/", "access": "Federal land patents and survey plats", "cost": "Free"},
    {"jurisdiction": "US", "record_type": "offender", "source": "Federal Bureau of Prisons inmate locator", "url": "https://www.bop.gov/inmateloc/", "access": "Free federal inmate lookup", "cost": "Free"},
    {"jurisdiction": "US", "record_type": "sex_offender", "source": "National Sex Offender Public Website (NSOPW)", "url": "https://www.nsopw.gov/", "access": "Free multi-state registry search", "cost": "Free"},
    {"jurisdiction": "US", "record_type": "vital", "source": "Social Security Death Index (via genealogy mirrors)", "url": "https://www.familysearch.org/", "access": "SSDI entries via FamilySearch (free account) and other mirrors", "cost": "Free mirrors vary"},
    {"jurisdiction": "US", "record_type": "licensing", "source": "FCC license search (ULS)", "url": "https://wireless2.fcc.gov/UlsApp/UlsSearch/searchLicense.jsp", "access": "Free radio license lookup", "cost": "Free"},
    {"jurisdiction": "US", "record_type": "ucc", "source": "State UCC central filing (route via Search Systems)", "url": "https://publicrecords.searchsystems.net/", "access": "UCC is state-filed; directory routes to the right state system", "cost": "Varies"},
    # ---- Generic state routes (directories) ----
    {"jurisdiction": "STATE", "record_type": "court", "source": "Search Systems state court directory", "url": "https://publicrecords.searchsystems.net/", "access": "Routes to each state's court record portals", "cost": "Free directory"},
    {"jurisdiction": "STATE", "record_type": "business", "source": "BRB Publications state business registries", "url": "https://www.brbpublications.com/", "access": "Directory of Secretary of State business searches", "cost": "Free directory"},
    {"jurisdiction": "STATE", "record_type": "property", "source": "County assessor/GIS via Search Systems", "url": "https://publicrecords.searchsystems.net/", "access": "Property records are county-level; directory routes by county", "cost": "Free directory; county fees vary"},
    {"jurisdiction": "STATE", "record_type": "marriage", "source": "County clerk marriage records (route via Search Systems)", "url": "https://publicrecords.searchsystems.net/", "access": "Marriage licenses are county-clerk records", "cost": "Copy fees vary"},
    {"jurisdiction": "STATE", "record_type": "vital", "source": "State vital records offices (CDC directory)", "url": "https://www.cdc.gov/nchs/w2w/index.htm", "access": "CDC 'Where to Write' routes to each state's vital office", "cost": "Certificate fees apply"},
    {"jurisdiction": "STATE", "record_type": "licensing", "source": "State licensing boards (route via BRB)", "url": "https://www.brbpublications.com/", "access": "Professional license verification by state board", "cost": "Free directory"},
    {"jurisdiction": "STATE", "record_type": "offender", "source": "State DOC offender locators (route via Search Systems)", "url": "https://publicrecords.searchsystems.net/", "access": "Each state DOC runs its own offender search", "cost": "Free directory"},
]

RECORD_TYPES = sorted({e["record_type"] for e in DIRECTORY})


def lookup(
    jurisdiction: Optional[str] = None,
    record_type: Optional[str] = None,
) -> List[Dict[str, str]]:
    """Return directory entries matching jurisdiction/record type.

    A state code (e.g. "IN") returns that state's entries plus
    federal (US) and generic state-route (STATE) entries. With no
    jurisdiction, Indiana + federal + generic routes are returned
    (Mat's home jurisdiction default).
    """
    jur = (jurisdiction or "IN").strip().upper()
    rtype = (record_type or "").strip().lower()
    out: List[Dict[str, str]] = []
    for entry in DIRECTORY:
        if entry["jurisdiction"] not in (jur, "US", "STATE"):
            continue
        if rtype and entry["record_type"] != rtype:
            continue
        out.append(dict(entry))
    return out


def build_markdown(
    jurisdiction: Optional[str] = None,
    record_type: Optional[str] = None,
    subject: str = "",
) -> Dict[str, Any]:
    """Build a Markdown records-route document for a subject.

    Returns:
        Dict with markdown, entries, jurisdiction.
    """
    entries = lookup(jurisdiction, record_type)
    jur = (jurisdiction or "IN").strip().upper()
    lines: List[str] = [
        f"# Public records routes — {subject or 'subject'} ({jur})",
        "",
        "Official sources only. Directory routing via Search Systems "
        "and BRB Publications; agency records may charge copy fees.",
        "",
    ]
    by_type: Dict[str, List[Dict[str, str]]] = {}
    for entry in entries:
        by_type.setdefault(entry["record_type"], []).append(entry)
    for rtype in sorted(by_type):
        lines.append(f"## {rtype.replace('_', ' ').title()}")
        for entry in by_type[rtype]:
            lines.append(
                f"- **{entry['source']}** — {entry['url']}\n"
                f"  Access: {entry['access']} · Cost: {entry['cost']}"
            )
        lines.append("")
    return {
        "markdown": "\n".join(lines),
        "entries": entries,
        "jurisdiction": jur,
        "record_types": sorted(by_type),
    }
