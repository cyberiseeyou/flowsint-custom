"""AI-facing guidance catalog for registry enrichers.

Every enricher carries structured guidance so the chat assistant
(and the investigator, through the registry browser) can select
tools by fit to the goal instead of by name recognition:

- ``purpose`` — what the tool does, in one sentence.
- ``required_inputs`` — the node type it accepts plus the
  identifier/data requirements that make a run worthwhile.
- ``expected_outputs`` — the node type it produces plus the key
  data and relationship labels a successful run returns.
- ``when_to_use`` — scenarios the tool fits.
- ``when_not_to_use`` — scenarios where it misleads, wastes a
  run, or cannot work (limitations live here).
- ``prerequisites`` — keys, host services, graph state, or
  earlier enrichers the run depends on.

The table is curated per enricher (grouped by mechanism, like
``enricher_posture``) rather than derived from name heuristics,
because selection quality depends on mechanism details a name
cannot carry (``phone_to_infos`` probes three platforms with a
hardcoded +33 country code; ``individual_to_records`` only routes
to sources and fetches nothing). Base facts that must never drift
from the code — input/output node types, category, and required
vault keys — are merged in deterministically from registry
metadata by :func:`guidance_for`. A unit test asserts every
registered enricher has a curated entry, so adding an enricher
forces a guidance decision at review time. Guidance text was
verified against each enricher's source (host-backed tools
against their host-API contract and docstrings); no capability
is claimed that the code does not implement.

Selection doctrine encoded for the assistant: pick by fit to the
investigator's goal using this guidance; the phased next-steps
list is advisory input, not an order. Settled enricher/target
pairs stay settled — the run ledger enforces that server-side
regardless of what the assistant asks for.
"""
from typing import Any, Dict, List, Optional, Tuple

from .enricher_posture import posture_for

# Shared prerequisite / limitation fragments (kept identical
# across entries so the assistant sees one vocabulary).
AUTH_INDIVIDUAL = (
    "target passes the enrichment gate (primary_subject or "
    "family_member with enrichment_allowed=true)"
)
HOST_API = "host OSINT API (tps_project on the Kali box) reachable"
SETTLED = (
    "the run ledger shows this enricher already settled on this "
    "target with no new identifiers since that run"
)
GATE_LEADS = (
    "identity_verification evidence on the record; unverified or "
    "ambiguous candidates produce a leads Document and an "
    "incomplete job instead of graph fan-out"
)
NAME_SEED = "full name on the Individual node"
LOCATION_HELPS = "known city/state or address history on the node (strongly improves matching)"

_GuidanceTuple = Tuple[str, Tuple[str, ...], Tuple[str, ...], Tuple[str, ...], Tuple[str, ...], Tuple[str, ...]]


def _g(
    purpose: str,
    requires: Tuple[str, ...],
    returns: Tuple[str, ...],
    use_when: Tuple[str, ...],
    avoid_when: Tuple[str, ...],
    prerequisites: Tuple[str, ...] = (),
) -> _GuidanceTuple:
    """Pack one curated guidance entry (see module docstring)."""
    return (purpose, requires, returns, use_when, avoid_when, prerequisites)


GUIDANCE: Dict[str, _GuidanceTuple] = {
    # --- ASN / CIDR / network datasets ---
    "asn_to_cidrs": _g(
        "List the CIDR prefixes announced by an autonomous system (ASNMAP via PDCP).",
        ("ASN node with asn_str (e.g. AS15169)",),
        ("CIDR nodes (network prefixes) linked to the ASN",),
        ("expanding an ASN into its address space before IP-level work", "scoping which prefixes an organization announces"),
        ("you only need the ASN's identity, not its prefixes — asn_to_cidrs adds range data only", SETTLED),
        ("PDCP_API_KEY vault key configured",),
    ),
    "cidr_to_ips": _g(
        "Expand a CIDR prefix into its individual IP addresses (MAPCIDR).",
        ("CIDR node with a network value",),
        ("Ip nodes for addresses in the prefix",),
        ("enumerating hosts in a small prefix for follow-up IP enrichment",),
        ("the prefix is large (a /16 or bigger yields thousands of nodes)", "you need live-host discovery — this enumerates addresses, it does not probe them"),
        (),
    ),
    "domain_to_asn": _g(
        "Resolve a domain to the autonomous system hosting it (ASNMAP via PDCP).",
        ("Domain node",),
        ("ASN node (asn_str, number, name, country) with HOSTED_IN edge",),
        ("attributing a domain's infrastructure to a network operator", "pivoting from a domain to ASN-level expansion (asn_to_cidrs)"),
        ("you need the domain's IP addresses themselves — use domain_to_ip/domain_to_dns", SETTLED),
        ("PDCP_API_KEY vault key configured",),
    ),
    "domain_to_dns": _g(
        "Resolve a domain's A/AAAA records with dnsx (PDCP-backed).",
        ("Domain node",),
        ("Ip nodes with RESOLVES_TO edges",),
        ("getting current DNS answers including IPv6 when requested", "confirming which addresses a domain resolves to now"),
        ("you need historical DNS — this returns current answers only", SETTLED),
        (),
    ),
    "domain_to_ip": _g(
        "Resolve a domain name to IP addresses via public DNS.",
        ("Domain node",),
        ("Ip nodes with RESOLVES_TO edges",),
        ("the basic domain-to-address pivot before IP enrichment",),
        ("you need record-level detail beyond addresses (MX/TXT etc. are not returned)", SETTLED),
        (),
    ),
    "domain_to_root_domain": _g(
        "Reduce a subdomain to its root (registrable) domain by local parsing.",
        ("Domain node (subdomain)",),
        ("Domain node for the root domain with HAS_SUBDOMAIN edge",),
        ("normalizing a subdomain before WHOIS/subdomain work",),
        ("the node already is the root domain", SETTLED),
        (),
    ),
    "domain_to_subdomains": _g(
        "Find subdomains of a domain from certificate-transparency data (crt.sh).",
        ("Domain node (root domain works best)",),
        ("Domain nodes for discovered subdomains with HAS_SUBDOMAIN edges",),
        ("mapping a target's subdomain surface passively", "finding forgotten hosts before website enrichment"),
        ("you need subdomains with no certificate history — CT data cannot see them", SETTLED),
        (),
    ),
    "domain_to_tls": _g(
        "Fetch TLS/certificate information for a domain's HTTPS service (httpx).",
        ("Domain node with a reachable HTTPS service",),
        ("Website node carrying TLS data (TLS_INFO)", "certificate details in the website record"),
        ("checking certificate issuer/validity and TLS posture", "confirming a host serves HTTPS and what certificate it presents"),
        ("OPSEC matters — this handshakes with the target host and appears in its logs", "the host has no HTTPS service", SETTLED),
        (),
    ),
    "domain_to_website": _g(
        "Fetch a domain's website and capture its metadata (title, status, headers).",
        ("Domain node",),
        ("Website node (url, title, description, status_code, headers) with HAS_WEBSITE edge",),
        ("establishing what a domain serves before deeper website enrichment", "getting the canonical URL/redirects for a domain"),
        ("OPSEC matters — this fetches the target site directly", "you only need DNS/WHOIS facts (passive tools cover those)", SETTLED),
        (),
    ),
    "domain_to_whois": _g(
        "Look up current WHOIS registration data for a domain.",
        ("Domain node",),
        ("Whois node (registrar, organization, email, creation/expiration dates)", "registrant Organization/Individual links when present"),
        ("identifying a domain's registrar and registration dates", "finding registrant contact pivots"),
        ("you need registration history — use domain_to_whois_history/domain_to_history", "the domain is privacy-shielded and current WHOIS is redacted (history may still help)", SETTLED),
        (),
    ),
    "domain_to_history": _g(
        "Retrieve a domain's historical WHOIS/ownership records via Whoxy.",
        ("Domain node",),
        ("related Domain nodes plus historical registrant emails/phones/addresses (HAS_EMAIL, HAS_PHONE, LIVES_AT)",),
        ("tracing past owners/contacts of a domain", "finding domains that shared historical registration data"),
        ("current registration facts suffice — domain_to_whois is keyless", SETTLED),
        ("WHOXY_API_KEY vault key configured",),
    ),
    "domain_to_whois_history": _g(
        "Retrieve WHOIS history records (registrants, registrars, contacts) via WhoisXML.",
        ("Domain node",),
        ("Whois nodes per historical record with REGISTERED_BY/HAS_EMAIL links",),
        ("building a domain ownership timeline", "pivoting on historical registrant emails/organizations"),
        ("Whoxy history already covered the domain and nothing new is expected", SETTLED),
        ("WHOISXML_API_KEY vault key configured",),
    ),
    "ip_to_asn": _g(
        "Resolve an IP address to its autonomous system (ASNMAP via PDCP).",
        ("Ip node with an address",),
        ("ASN node with BELONGS_TO edge",),
        ("attributing an IP to its network operator", "pivoting from an IP to ASN prefix expansion"),
        ("you need geolocation/ISP only — ip_to_infos is keyless", SETTLED),
        ("PDCP_API_KEY vault key configured",),
    ),
    "ip_to_domain": _g(
        "Find domain names for an IP via reverse DNS (PTR) and certificate-transparency data.",
        ("Ip node with an address",),
        ("Domain nodes with REVERSE_RESOLVES_TO edges",),
        ("identifying hostnames pointed at an IP", "pivoting from infrastructure back to named domains"),
        ("the IP is shared hosting/CDN space — results name unrelated tenants", SETTLED),
        (),
    ),
    "ip_to_infos": _g(
        "Get geolocation and ISP data for an IP address (ip-api.com).",
        ("Ip node with an address",),
        ("the Ip node enriched with latitude/longitude, country, city, isp",),
        ("placing an IP geographically and naming its ISP", "filling Ip node fields after domain_to_ip"),
        ("you need ASN ownership — use ip_to_asn", "treating IP geolocation as a person's location (it locates the network endpoint, often a VPN/datacenter)", SETTLED),
        (),
    ),
    "ip_to_fraudscore": _g(
        "Score an IP's fraud/risk reputation via Scamalytics.",
        ("Ip node with an address",),
        ("RiskProfile node (overall_risk_score, risk_level, risk factors) with HAS_RISK_PROFILE edge",),
        ("triaging whether an IP looks like VPN/proxy/fraud infrastructure", "adding a risk signal to an infrastructure picture"),
        ("you need identity attribution — a risk score identifies nobody", SETTLED),
        ("SCAMLYTICS_USERNAME and SCAMLYTICS_API_KEY vault keys configured",),
    ),
    "ip_to_ports": _g(
        "Port-scan an IP to discover open ports and services (naabu via PDCP).",
        ("Ip node with an address", "scan mode param (defaults to passive PDCP-database mode; active mode scans the target directly)",),
        ("Port nodes (number, protocol, state, service, banner) with HAS_PORT edges",),
        ("mapping exposed services on a target IP", "confirming a suspected service is reachable"),
        ("OPSEC matters — scanning is target-visible even when executed by PDCP", "the IP is shared infrastructure you have no reason to scan", SETTLED),
        (),
    ),
    "org_to_asn": _g(
        "Find autonomous systems registered to an organization (ASNMAP via PDCP).",
        ("Organization node with a name",),
        ("ASN nodes with BELONGS_TO edges",),
        ("mapping an organization's network footprint", "pivoting from an org to its prefixes"),
        ("the organization operates no ASN (most small orgs do not)", SETTLED),
        ("PDCP_API_KEY vault key configured",),
    ),
    "org_to_domains": _g(
        "Find domains registered by an organization via reverse WHOIS (Whoxy).",
        ("Organization node with a name",),
        ("Domain nodes (HAS_REGISTERED_DOMAIN) plus registrant email/phone/address links",),
        ("enumerating an organization's domain footprint", "pivoting from an org to its web properties"),
        ("the org name is generic — reverse WHOIS will mix in namesakes", SETTLED),
        ("WHOXY_API_KEY vault key configured",),
    ),
    "org_to_infos": _g(
        "Enrich an organization from France's SIRENE registry (SIREN/SIRET, activity, HQ address, officers).",
        ("Organization node with a French company name or SIREN",),
        ("the Organization node enriched with SIRENE fields", "headquarters Location and leader (dirigeants) links"),
        ("the organization is French and registry facts are needed",),
        ("the organization is not French — SIRENE covers France only", SETTLED),
        (),
    ),
    "domain_to_dummy": _g(
        "Test fixture: fabricates a dummy subdomain and email for a domain. Produces synthetic data only.",
        ("Domain node",),
        ("synthetic Domain (sub.<domain>) and Email (<domain>@domain.com) nodes",),
        ("testing graph/SSE behavior with throwaway data",),
        ("any real investigation — output is fabricated and must never be treated as evidence",),
        (),
    ),
    "ip_to_dummy_domains": _g(
        "Test fixture: fabricates dummy domains for an IP to exercise incremental graph updates.",
        ("Ip node",),
        ("synthetic Domain nodes with HOSTS edges",),
        ("testing SSE incremental updates",),
        ("any real investigation — output is fabricated",),
        (),
    ),
    # --- Breach / leak / infostealer datasets ---
    "domain_to_dehashed": _g(
        "Search DeHashed breach data for records tied to a domain.",
        ("Domain node",),
        ("Individual nodes built from breach records (names, emails, phones, addresses) with CONNECTION_WITH edges",),
        ("finding people/accounts exposed under a domain in breaches", "pivoting from a domain to named individuals in leak data"),
        ("expecting current contact data — breach records are historical snapshots", SETTLED),
        ("DEHASHED_API_KEY vault key configured",),
    ),
    "email_to_breaches": _g(
        "List known breaches containing an email via Have I Been Pwned's API.",
        ("Email node with a full address",),
        ("breach records (FOUND_IN_BREACH) naming each breach the email appears in",),
        ("confirming breach exposure with the canonical HIBP dataset", "dating when an address first appeared in leaks"),
        ("you need paste exposure too — email_to_hibp covers breaches + pastes keylessly", SETTLED),
        ("HIBP_API_KEY vault key configured",),
    ),
    "email_to_hibp": _g(
        "Check an email's breach and paste exposure via HIBP unified search (no key).",
        ("Email node with a full address",),
        ("Document breach/paste report (HAS_BREACH_REPORT)",),
        ("a keyless breach-exposure check", "paste sightings alongside breaches"),
        ("you need the structured per-breach list from the official API — email_to_breaches", SETTLED),
        (HOST_API,),
    ),
    "email_to_xposedornot": _g(
        "Check an email's breach exposure via XposedOrNot.",
        ("Email node with a full address",),
        ("Document breach report (HAS_BREACH_REPORT)",),
        ("a second independent breach-exposure source", "corroborating HIBP results"),
        ("a single breach source already settled the question and no corroboration is needed", SETTLED),
        (HOST_API,),
    ),
    "email_to_intelligence": _g(
        "Search DeHashed breach data for records tied to an email address.",
        ("Email node with a full address",),
        ("Individual nodes from breach records (names, phones, addresses, usernames)",),
        ("attributing an email to a person via breach records", "finding other identifiers that co-occur with the email in leaks"),
        ("treating breach-record fields as verified current facts", SETTLED),
        ("DEHASHED_API_KEY vault key configured",),
    ),
    "ip_to_intelligence": _g(
        "Search DeHashed breach data for records tied to an IP address.",
        ("Ip node with an address",),
        ("Individual nodes from breach records mentioning the IP",),
        ("finding accounts/people associated with an IP in leak data",),
        ("the IP is dynamic/shared — breach mentions may belong to other subscribers", SETTLED),
        ("DEHASHED_API_KEY vault key configured",),
    ),
    "username_to_dehashed": _g(
        "Search DeHashed breach data for records tied to a username.",
        ("Username node with a handle value",),
        ("Individual nodes from breach records (emails, names, addresses)",),
        ("attributing a handle to a person via breach records", "finding emails that co-occur with the handle in leaks"),
        ("the handle is a common word — breach hits will mix many people", SETTLED),
        ("DEHASHED_API_KEY vault key configured",),
    ),
    "email_to_device_hudsonrock": _g(
        "Look up infostealer-infected devices associated with an email (Hudson Rock).",
        ("Email node with a full address",),
        ("Device nodes (OS, IPs, first/last seen) with ASSOCIATED_WITH_DEVICE edges",),
        ("checking whether an email appears in infostealer logs", "device/IP pivots from stealer data"),
        ("expecting credential contents — this returns device association metadata", SETTLED),
        (),
    ),
    "phone_to_device_hudsonrock": _g(
        "Look up infostealer-infected devices associated with a phone number (Hudson Rock).",
        ("Phone node with a full number",),
        ("Device nodes with ASSOCIATED_WITH_DEVICE edges",),
        ("checking stealer-log association for a number",),
        ("the number is masked/partial — stealer lookup needs the full number", SETTLED),
        (),
    ),
    "username_to_device_hudsonrock": _g(
        "Look up infostealer-infected devices associated with a username (Hudson Rock).",
        ("Username node with a handle value",),
        ("Device nodes with ASSOCIATED_WITH_DEVICE edges",),
        ("checking stealer-log association for a handle",),
        ("the handle is generic — device hits may belong to namesakes", SETTLED),
        (),
    ),
    # --- Email identity / account discovery ---
    "email_to_domain": _g(
        "Extract the domain part of an email address by local parsing.",
        ("Email node",),
        ("Domain node with HAS_DOMAIN edge",),
        ("pivoting from an email to domain enrichment (WHOIS, subdomains)",),
        ("the domain is a mass-mail provider (gmail.com etc.) and domain enrichment would describe the provider, not the subject", SETTLED),
        (),
    ),
    "email_to_username": _g(
        "Extract the local-part username from an email address by local parsing.",
        ("Email node",),
        ("Username node with HAS_USERNAME edge",),
        ("seeding username sweeps (Sherlock/Maigret/Blackbird) from an email",),
        ("the local part is a role address (info@, admin@) — sweeps would chase the role, not a person", SETTLED),
        (),
    ),
    "email_to_domains": _g(
        "Find domains registered with an email address via reverse WHOIS (Whoxy).",
        ("Email node with a full address",),
        ("Domain nodes (HAS_REGISTERED_DOMAIN) plus registrant phone/address/org links",),
        ("finding web properties a person registered with this email", "pivoting from an email to owned domains"),
        ("the email is a privacy-proxy or role address", SETTLED),
        ("WHOXY_API_KEY vault key configured",),
    ),
    "email_to_gravatar": _g(
        "Look up the Gravatar profile/avatar for an email by MD5 hash.",
        ("Email node with a full address",),
        ("Gravatar node (exists, avatar URLs, display name, location, about-me) with HAS_GRAVATAR edge",),
        ("getting a photo/name for an email cheaply", "confirming an address is a real person's mailbox"),
        ("expecting coverage — only Gravatar-registered addresses return a profile", SETTLED),
        (),
    ),
    "email_to_emailrep": _g(
        "Get EmailRep reputation, age signals, and linked profiles for an email.",
        ("Email node with a full address",),
        ("reputation data (HAS_REPUTATION) plus linked profile Websites (REGISTERED_ON/HAS_ACCOUNT)",),
        ("assessing whether an email is established, disposable, or risky", "finding profiles EmailRep already links to the address"),
        ("the job ends incomplete when EmailRep sources are unchecked — read sources_checked before concluding", SETTLED),
        (),
    ),
    "email_to_behindtheemail": _g(
        "Find accounts, names, and locations tied to an email via BehindTheEmail.",
        ("Email node with a full address",),
        ("Website/profile links (REGISTERED_ON, HAS_PROFILE) with name/location signals",),
        ("attributing an email to accounts and a name", "a people-search-adjacent source for email owners"),
        ("treating returned names as verified identity without corroboration", SETTLED),
        (HOST_API,),
    ),
    "email_to_blackbird": _g(
        "Find accounts registered to an email across Blackbird's site list.",
        ("Email node with a full address",),
        ("SocialAccount nodes with HAS_ACCOUNT edges",),
        ("enumerating where an email is registered", "discovering usernames tied to the email"),
        ("OPSEC matters — Blackbird probes platforms for the target email", "a registration-signal sweep (Holehe/SocialScan) already settled this and no new sites are expected", SETTLED),
        (HOST_API,),
    ),
    "email_to_holehe": _g(
        "Find sites an email is registered on via Holehe's registration/reset checks.",
        ("Email node with a full address",),
        ("Website nodes for sites where the email is registered (REGISTERED_ON)",),
        ("enumerating account registrations for an email",),
        ("OPSEC matters — Holehe hits registration/reset endpoints and can trigger site-side actions and mail to the subject", "you cannot tolerate any chance of notifying the subject", SETTLED),
        (HOST_API,),
    ),
    "email_to_socialscan": _g(
        "Get SocialScan registration signals (taken/available/unknown) for an email.",
        ("Email node with a full address",),
        ("Document report plus profile/username links (HAS_PROFILE, HAS_USERNAME)",),
        ("a registration-signal sweep for an email", "deriving candidate usernames from registration data"),
        ("OPSEC matters — SocialScan probes platforms for the target email", SETTLED),
        (HOST_API,),
    ),
    "email_to_zehef": _g(
        "Collect Gravatar/GitHub profiles, breaches, and pastes for an email via Zehef.",
        ("Email node with a full address",),
        ("profile Websites (HAS_PROFILE, REGISTERED_ON) and username links",),
        ("a combined profile + breach/paste sweep for an email in one run",),
        ("OPSEC matters — Zehef performs account-existence checks against sites", SETTLED),
        (HOST_API,),
    ),
    "email_to_tps": _g(
        "Reverse-lookup an email's owner on TruePeopleSearch.",
        ("Email node with a full address",),
        ("Individual holder node(s) with HAS_EMAIL edges and temporal-relevance verdicts", "owner fan-out only for temporally overlapping holders"),
        ("attributing an unknown email to a person", "checking who else is associated with an address"),
        ("treating every associated person as a contact of the subject — shared/reassigned addresses produce holders, not associates", SETTLED),
        (HOST_API,),
    ),
    # --- Phone ---
    "phone_to_tps": _g(
        "Reverse-lookup a phone number's holders on TruePeopleSearch with temporal-relevance discipline.",
        ("Phone node with a full 10-digit number",),
        ("Individual holder node(s) with HAS_PHONE edges carrying reported tenure dates", "temporal-relevance verdict per holder; only overlapping holders fan out"),
        ("attributing an unknown number to its current holder", "checking number tenure before treating a holder as connected to the subject"),
        ("the number is masked/partial — complete it first (people-search partials reconcile when a full number surfaces)", "assuming a prior holder knows the subject — non-overlapping holders are number reuse", SETTLED),
        (HOST_API,),
    ),
    "phone_to_prior_holder": _g(
        "Flag prior/associated holders of a number who may connect to the POI's places or people (TPS reverse data).",
        ("Phone node with a full number", "a POI Individual in the graph whose footprint holders are compared against"),
        ("Document report plus restricted holder Individuals with inferred, needs_review connection flags and temporal verdicts",),
        ("deciding whether a number's other holders are relevant to the POI or mere reuse", "surfacing holders sharing the POI's cities/relatives"),
        ("you only need the current holder — phone_to_tps is the direct lookup", "treating flagged holders as established associates (they stay restricted until promoted)", SETTLED),
        (HOST_API,),
    ),
    "phone_to_cnam": _g(
        "Look up the caller-ID name (CNAM) registered for a phone number (FreeCNAM).",
        ("Phone node with a full number",),
        ("CNAM record on the Phone node (HAS_CNAM_RECORD) plus a holder Individual when a name resolves (HAS_PHONE)",),
        ("naming a number's subscriber quickly", "corroborating a TPS holder attribution"),
        ("expecting CNAM for mobile/VoIP numbers — coverage is landline-heavy and gaps end incomplete", SETTLED),
        (HOST_API,),
    ),
    "phone_to_carrier": _g(
        "Look up a phone number's carrier via Veriphone.",
        ("Phone node with a full number",),
        ("the Phone node enriched with carrier/country",),
        ("identifying the carrier for carrier-specific follow-up", "validating number metadata"),
        ("you need line type/validity detail — phone_to_validator covers more", SETTLED),
        ("VERIPHONE_API_KEY vault key configured",),
    ),
    "phone_to_validator": _g(
        "Validate a phone number and get carrier, line type, rate center, and complaint signals.",
        ("Phone node with a full number",),
        ("validation record on the Phone node (HAS_VALIDATION)",),
        ("checking whether a number is real, active, and what kind of line it is", "rate-center geography for a number"),
        ("you need the holder's identity — use phone_to_tps/phone_to_cnam", SETTLED),
        (HOST_API,),
    ),
    "phone_to_phoneinfoga": _g(
        "Parse a phone number for country/format/carrier reference data (PhoneInfoga, host-side).",
        ("Phone node with a number",),
        ("the Phone node enriched with parsed country/format data",),
        ("normalizing and sanity-checking a number before reverse lookups",),
        ("expecting holder identity or search results — this is parsing/reference data only", SETTLED),
        (HOST_API,),
    ),
    "phone_to_infos": _g(
        "Check whether a phone number is registered on Amazon, Snapchat, or Instagram (Ignorant modules).",
        ("Phone node with a valid number",),
        ("per-platform registration results for Amazon/Snapchat/Instagram",),
        ("checking those three platforms for a number's accounts",),
        ("the number is not French — the implementation hardcodes country code +33, so non-+33 numbers are checked incorrectly", "you need broad platform coverage — only three platforms are probed", SETTLED),
        (),
    ),
    "phone_to_oldphonebook": _g(
        "Find historic landline holders of a number by year in digitized phone directories (Library of Congress).",
        ("Phone node with a full landline number",),
        ("historic listing records (HAS_HISTORIC_LISTINGS) plus holder Individuals with LIVED_AT/LIVES_AT links",),
        ("tracing who held a landline in past decades", "historical address/holder research for older subjects"),
        ("the number is a modern mobile/VoIP line — directories predate them", SETTLED),
        (HOST_API,),
    ),
    "phone_to_variants": _g(
        "Search every punctuation format of a phone number across search engines.",
        ("Phone node with a full number",),
        ("Website result pages (FOUND_ON) plus a search report Document",),
        ("finding web mentions of a number written in any format", "catching listings/scams that publish the number"),
        ("the number is partial — variants need all digits", SETTLED),
        (HOST_API,),
    ),
}

GUIDANCE.update({
    # --- People search (verification-gated) ---
    "individual_to_tps": _g(
        "Search TruePeopleSearch for a person's phones, emails, address history, relatives, and associates.",
        (NAME_SEED, LOCATION_HELPS, "seed anchors (known addresses, prior cities, employment, birth data) when available — the verification gate checks candidates against them"),
        ("verified Individual record: phones, emails, dated address history, relatives/associates (restricted until promoted)", GATE_LEADS),
        ("the subject has little or no contact/family/address data", "the first broad identity sweep on a primary subject", "masked identifiers from other sources need completion"),
        ("the target is restricted or not yet promoted", SETTLED, "the seed is a bare common name with no location or anchors — seed anchors first to avoid wrong-person leads"),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_thatsthem": _g(
        "Search ThatsThem for birth data, aliases, address history, family, and masked contact identifiers.",
        (NAME_SEED, LOCATION_HELPS),
        ("verified Individual record with partial (masked) phones/emails stored as partial identifiers", "address history and family/associate candidates", GATE_LEADS),
        ("a second independent people-search corroboration is needed", "partial identifiers are useful corroboration even when masked", "birth/alias data is missing"),
        ("the target is restricted", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_anywho": _g(
        "Search AnyWho for address history with years, relatives, and contact prefixes.",
        (NAME_SEED, LOCATION_HELPS),
        ("verified Individual record: dated addresses (LIVES_AT/LIVED_AT), relatives, phone/email prefixes as partials", GATE_LEADS),
        ("address chronology with year ranges is the goal", "relatives corroboration from another aggregator"),
        ("the target is restricted", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_ftn": _g(
        "Search FamilyTreeNow for a person's profile: relatives, associates, addresses, phones.",
        (NAME_SEED, LOCATION_HELPS),
        ("verified Individual record with relatives/associates (RELATED_TO, ASSOCIATED_WITH) and address/phone data", GATE_LEADS),
        ("family structure is the goal — FTN is strong on relatives", "corroborating TPS family data"),
        ("the target is restricted", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_idcrawl": _g(
        "Search IDCrawl for a background record: relatives, addresses, and profile/username candidates.",
        (NAME_SEED, LOCATION_HELPS),
        ("verified Individual record plus username/profile candidates (HAS_USERNAME, HAS_ACCOUNT)", GATE_LEADS),
        ("username discovery for a person is the goal", "a background-record sweep beyond contact data"),
        ("the target is restricted", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_fastpeoplesearch": _g(
        "Search FastPeopleSearch for contact, address, and family data.",
        (NAME_SEED, LOCATION_HELPS),
        ("verified Individual record: phones, emails, addresses, family/associates", GATE_LEADS),
        ("another independent people-search source for corroboration", "TPS/ThatsThem returned leads only and a different aggregator may verify"),
        ("the target is restricted", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_nuwber": _g(
        "Search Nuwber for full date of birth, phones, address history, and family (when not blocked).",
        (NAME_SEED, LOCATION_HELPS),
        ("verified Individual record including full DOB when available", GATE_LEADS),
        ("a full date of birth is needed to disambiguate namesakes", "another corroborating aggregator"),
        ("the target is restricted", "Nuwber is blocking requests — the run may return little; other aggregators are the fallback", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    # --- Court / vital / property records ---
    "individual_to_mycase": _g(
        "Search Indiana court records (MyCase) for a person's cases, parties, marriages/divorces, and dated addresses.",
        (NAME_SEED, "an Indiana tie (residence, prior residence, or known Indiana court geography)"),
        ("CourtCase nodes (case_number, court, filing_date, case_type, parties, charges, url) with INVOLVED_IN edges", "marriage/dissolution party links (MARRIED_TO, RELATED_TO) and children signals from dissolutions", "legal_name from court party entries"),
        ("the person has any Indiana tie — MyCase is a top early tool for Indiana subjects", "dated addresses, marriages, divorces, or court parties would deepen the timeline", "the investigator asks about court records in Indiana"),
        ("the person has no Indiana connection — MyCase covers Indiana courts only", "the target is restricted", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_judyrecords": _g(
        "Discover court cases for a person across multiple states via JudyRecords (first results page).",
        (NAME_SEED, LOCATION_HELPS),
        ("court-case records (HAS_RECORD, INVOLVED_IN) with case summaries",),
        ("court history outside Indiana is suspected", "a broad multi-state case discovery pass"),
        ("deep Indiana detail is needed — MyCase is authoritative there", "expecting exhaustive results — only the first page is harvested", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_imll": _g(
        "Search Indiana marriage licenses for a person (applicants, license dates, officiant).",
        (NAME_SEED, "an Indiana tie"),
        ("License nodes (license_number, issued_date, applicant_1, applicant_2, officiant) with HOLDS_LICENSE/MARRIED_TO edges", "legal_name evidence from license applicants"),
        ("marriage history or a spouse's identity is needed for an Indiana subject", "maiden/married name resolution"),
        ("no Indiana tie — licenses are Indiana-issued only", "divorce detail is needed — dissolutions live in MyCase", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_beacon": _g(
        "Find parcels a person owns via Beacon county parcel portals (name search).",
        (NAME_SEED, "a county/state context from the node's addresses when available"),
        ("Location parcel nodes (OWNS) with parcel photos/sketches when published (HAS_PHOTO, HAS_SKETCH)",),
        ("property ownership is the goal", "confirming a subject owns (vs rents) an address"),
        ("the person's counties are not on Beacon portals — coverage is county-by-county", "the target is restricted", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_records": _g(
        "Build a directory of official-source routes (court portals, registries, assessors, licensing, vital records) for the subject's jurisdiction.",
        (NAME_SEED, "jurisdiction signals from the node's graph locations (defaults to Indiana + federal + generic state routes)"),
        ("Document listing official sources with access/cost notes (HAS_RECORD)",),
        ("planning which official records to pull next for a jurisdiction", "the investigator asks where records would come from"),
        ("expecting actual records — this routes to sources and fetches nothing", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_registries": _g(
        "Search gift registries (The Knot, The Bump) for partner/event leads tied to a person.",
        (NAME_SEED, LOCATION_HELPS),
        ("registry records (HAS_RECORD) with partner/event Individuals (RELATED_TO)",),
        ("finding a spouse/partner or wedding/baby event context", "corroborating a relationship or life event"),
        ("expecting contact data — registries yield names, partners, and event dates/places", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    # --- Death / memorial / family ---
    "individual_to_legacy": _g(
        "Find obituaries for a person on Legacy.com and fan out the family structure from survivors.",
        (NAME_SEED, "death year when known (optional param narrows matches)"),
        ("obituary record (HAS_OBITUARY) plus survivor Individuals with stated/inferred family edges",),
        ("the person is deceased or likely deceased", "family structure from 'survived by' text is the goal", "death date/place confirmation"),
        ("the person is known living", "expecting contact data for survivors beyond names/locations in the obituary", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_findagrave": _g(
        "Find Find a Grave memorials: cemetery, burial, family links, and obituary survivors.",
        (NAME_SEED, "location hint when available (optional param)"),
        ("memorial record (HAS_MEMORIAL, BURIED_AT) with family-link Individuals and survivor data",),
        ("the person is deceased and burial/family links are needed", "corroborating death facts and relatives"),
        ("the person is known living", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_coresidence": _g(
        "Infer possible co-residents and family roles from shared addresses already in the graph.",
        ("Individual node present in the graph with Location links (address history collected)", "other Individuals sharing those Locations in the graph"),
        ("co-resident Individuals with LIVES_AT/LIVED_AT overlap evidence", "inferred role candidates (MARRIED_TO/RELATED_TO) flagged for review, plus a HAS_RECORD summary"),
        ("'who lived with X, and when' is the goal", "family roles may hide in shared-address data"),
        ("the graph has no address history yet — run people-search first", "treating inferred roles as stated facts (they are candidates for investigator review)", SETTLED),
        (AUTH_INDIVIDUAL,),
    ),
    "individual_to_family_graph": _g(
        "Assemble the family picture from graph evidence already collected (relatives, obituaries, co-residence, court parties).",
        ("Individual node with family evidence already in the graph (people-search, obituary, MyCase, co-residence runs)",),
        ("Document family tree with per-relative facts and gaps (HAS_FAMILY_GRAPH)", "deterministic two-hop kinship candidates as inferred, needs_review RELATED_TO edges"),
        ("the family picture needs synthesis after collection", "identifying which relatives still lack phone/address/photo"),
        ("the graph is still thin — collect people-search/obituary data first", "expecting new external collection (harvest-only; it runs no enrichers on relatives)", SETTLED),
        (AUTH_INDIVIDUAL,),
    ),
    # --- Discovery sweeps ---
    "individual_to_dorks": _g(
        "Run templated search-engine dork queries for a subject across DuckDuckGo/Bing/Google/Yandex via real Chrome.",
        (NAME_SEED, "linked emails/phones/usernames in the graph widen the dork targets"),
        ("Website evidence nodes (FOUND_ON) with query+engine recorded", "summary Document including per-engine blocks (captcha/consent walls reported)"),
        ("web-presence evidence beyond aggregators is needed", "finding mentions of the subject's identifiers on the open web"),
        ("expecting structured contact data — results are web pages to review", "OPSEC posture is standard/active in effect: queries run from the investigator's real Chrome profile", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_email_permutations": _g(
        "Generate candidate email addresses from a person's name and batch-check them against existence signals (Gravatar, optional breach presence).",
        (NAME_SEED, "birth year when known (adds suffix patterns)", "target domains when known (optional param)"),
        ("validated candidate Email nodes flagged candidate + needs_review (HAS_EMAIL)", "unvalidated permutations kept as leads in a Document"),
        ("no email is known for the subject yet", "testing likely address patterns at a known employer/domain"),
        ("treating a validated candidate as the subject's address — a signal proves existence, not ownership", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_domains": _g(
        "Find domains registered by a person via reverse WHOIS (Whoxy).",
        (NAME_SEED,),
        ("Domain nodes (HAS_REGISTERED_DOMAIN) plus registrant email/phone/address links",),
        ("finding web properties a person owns", "pivoting from a person to their domains"),
        ("the name is common — reverse WHOIS mixes namesakes", SETTLED),
        (AUTH_INDIVIDUAL, "WHOXY_API_KEY vault key configured"),
    ),
    "individual_to_organization": _g(
        "Find French organizations (SIRENE) associated with a person.",
        (NAME_SEED, "a French connection (person is a French company officer/entrepreneur)"),
        ("Organization nodes (WORKS_FOR) with SIRENE registry fields",),
        ("the subject is tied to French companies",),
        ("the subject has no French business ties — SIRENE covers France only", SETTLED),
        (AUTH_INDIVIDUAL,),
    ),
    "individual_to_photos": _g(
        "Collect, hash, and dedupe photos of a subject from graph-linked sources (Gravatar, GitHub, social profiles, memorials).",
        (NAME_SEED, "linked emails (Gravatar), usernames/social accounts (profile photos), or memorial evidence — unchecked sources end the job incomplete with named prerequisites"),
        ("Image nodes (HAS_IMAGE) with hashes and source provenance", "incomplete outcome listing sources_checked/unchecked and suggested_prerequisites when sources are missing"),
        ("a photo of the subject is needed", "photo-based pivots (reverse image) are planned"),
        ("no emails/usernames/accounts/memorials are linked yet — run the suggested prerequisite enrichers first", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_reverse_image": _g(
        "Run reverse-image provenance searches (Lens/Yandex/TinEye) on a subject's known photos.",
        ("Individual node with photos already collected (individual_to_photos first)",),
        ("Website source pages (FOUND_ON) where the photos appear, plus a records Document",),
        ("finding where a subject's photo is used online", "verifying a photo's origin/context"),
        ("no photos are collected yet", "OPSEC: subject photos are uploaded to reverse-image engines (standard posture)", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API, "photos present on the Individual (run individual_to_photos first)"),
    ),
    # --- Synthesis over the graph ---
    "individual_to_dossier": _g(
        "Build a deterministic, sourced Markdown dossier from graph data already collected (no LLM writing).",
        ("Individual node with collected graph data (identity, contact, addresses, family, accounts, court cases, documents)",),
        ("Document dossier (HAS_DOSSIER) with per-fact source provenance and open questions",),
        ("the investigator asks for a dossier/report", "a structured synthesis is needed after collection"),
        ("external collection is still needed — the dossier only synthesizes what exists", "a narrative AI-written report is wanted — use the Build dossier tool (build_dossier); individual_to_flm_summary is retired", SETTLED),
        (AUTH_INDIVIDUAL,),
    ),
    "individual_to_timeline": _g(
        "Build a dated subject timeline from the graph (birth/death, addresses, marriages, filings, accounts, documents).",
        ("Individual node with dated facts in the graph",),
        ("Document timeline (HAS_TIMELINE); undated facts listed separately, never assigned invented dates",),
        ("chronology questions ('where was X in 2012?')", "spotting gaps in the subject's dated history"),
        ("the graph has almost no dated facts — collect address/court data first", SETTLED),
        (AUTH_INDIVIDUAL,),
    ),
    "individual_to_flm_summary": _g(
        "Retired: formerly wrote a free-form LLM narrative report; now closes incomplete and points at the LLM dossier tool (Build dossier).",
        ("Individual node (the name stays registered so run-ledger history resolves)",),
        ("no Document and no LLM call — an incomplete job outcome with the retirement reason",),
        ("never for new work — use Build dossier (build_dossier) for the citation-validated LLM dossier, or individual_to_dossier for the deterministic dossier",),
        ("any narrative-report goal — this enricher is retired and produces nothing", SETTLED),
        (AUTH_INDIVIDUAL,),
    ),
    "individual_to_merge": _g(
        "Resolve duplicate Individual nodes for a person via the entity-resolution pipeline (review-first merges).",
        ("Individual node with possible duplicates in the sketch",),
        ("canonical Individual after resolution; duplicates annotated merged_into with MERGED_INTO edges (never deleted)", "structured merge proposals for investigator approval when auto-merge criteria are not met"),
        ("duplicate person nodes are suspected", "merge candidates need resolution"),
        ("expecting silent auto-merge — auto-merge requires same name + same birth month/year + corroborating identifier; everything else is a proposal", "the person has no duplicate candidates", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    # --- Location ---
    "location_to_tps": _g(
        "Reverse-lookup an address's residents on TruePeopleSearch.",
        ("Location node with a street address, city, and state",),
        ("Individual resident nodes with LIVES_AT edges and reported periods",),
        ("'who lived at this address' is the goal", "co-residence research for a subject's known address"),
        ("the address lacks a street component — TPS address search needs one", "treating all residents as associates (use periods/temporal relevance)", SETTLED),
        (HOST_API,),
    ),
    "location_to_beacon": _g(
        "Find the parcel record (owner, parcel data) for an address via Beacon county portals.",
        ("Location node with a street address (street address only is sent; city/state verified from results)",),
        ("parcel Location data with owner Individuals (OWNS, LIVES_AT)",),
        ("property ownership for a specific address", "confirming who owns a subject's address"),
        ("the county is not on a Beacon portal", SETTLED),
        (HOST_API,),
    ),
    "location_to_geocode": _g(
        "Add latitude/longitude to an address (US Census geocoder, Nominatim fallback) with precision provenance.",
        ("Location node with a street address",),
        ("the Location node enriched with latitude/longitude, geocode_source, geocode_precision, geocode_matched_address",),
        ("map display or imagery capture needs coordinates", "distance/area analysis"),
        ("the address has no street component — street-less addresses end incomplete rather than pinning a city centroid", "coordinates already exist (skipped unless force is set)", SETTLED),
        (),
    ),
    "location_to_imagery": _g(
        "Capture satellite, map, and Street View imagery of an address via Google Maps (real Chrome, host-side).",
        ("Location node with a street address (geocoded inline when coordinates are missing)",),
        ("up to three Image nodes (HAS_IMAGE): satellite overhead, map overhead, Street View facing the property with capture date/pano distance",),
        ("visual confirmation of a property", "documenting a location's appearance for the case file"),
        ("expecting Street View everywhere — no coverage is reported honestly and zero images ends incomplete", "the address cannot be geocoded", SETTLED),
        (HOST_API,),
    ),
    "location_to_birdseye": _g(
        "Capture a Bing Bird's Eye angled aerial view of an address.",
        ("Location node with a street address",),
        ("Image node (HAS_IMAGE) with the angled aerial capture",),
        ("an angled aerial perspective complements overhead satellite", "assessing structures/vehicles from an oblique view"),
        ("Bird's Eye coverage does not exist for the area — ends incomplete with sources noted", SETTLED),
        (HOST_API,),
    ),
    "location_to_historic_imagery": _g(
        "Capture archived satellite imagery vintages of an address (Esri Wayback).",
        ("Location node with a street address",),
        ("Image nodes (HAS_IMAGE) per vintage with capture dates",),
        ("how a property changed over time", "corroborating occupancy/structures in a past period"),
        ("expecting street-level detail — vintages are satellite overheads", SETTLED),
        (HOST_API,),
    ),
    # --- Username / social ---
    "username_to_sherlock": _g(
        "Find accounts for a username across ~400 sites (Sherlock, host-side).",
        ("Username node with a handle value",),
        ("SocialAccount nodes with HAS_ACCOUNT edges",),
        ("a first username sweep", "discovering where a handle is registered"),
        ("OPSEC: probes platform endpoints for the handle", "the handle is a common word/name — hits are candidates needing profile verification", SETTLED),
        (HOST_API,),
    ),
    "username_to_maigret": _g(
        "Find accounts for a username across 3000+ sites with profile extraction (Maigret, host-side).",
        ("Username node with a handle value",),
        ("SocialAccount nodes with extracted profile data (HAS_ACCOUNT)",),
        ("the deepest username sweep", "profile details (names, bios, links) beyond mere presence"),
        ("OPSEC: probes platform endpoints", "a quick presence check suffices — Sherlock/WhatsMyName are lighter", SETTLED),
        (HOST_API,),
    ),
    "username_to_blackbird": _g(
        "Find accounts for a username across 600+ sites (Blackbird, host-side).",
        ("Username node with a handle value",),
        ("SocialAccount nodes with HAS_ACCOUNT edges",),
        ("a mid-depth username sweep with a different site list than Sherlock/Maigret",),
        ("OPSEC: probes platform endpoints", SETTLED),
        (HOST_API,),
    ),
    "username_to_whatsmyname": _g(
        "Find accounts for a username across ~690 sites (WhatsMyName dataset).",
        ("Username node with a handle value",),
        ("SocialAccount nodes with HAS_ACCOUNT edges",),
        ("corroborating another sweep with an independent site list",),
        ("OPSEC: probes platform endpoints", SETTLED),
        (HOST_API,),
    ),
    "username_to_tookie": _g(
        "Find accounts for a username across ~400 sites (Tookie, host-side).",
        ("Username node with a handle value",),
        ("SocialAccount nodes with HAS_ACCOUNT edges",),
        ("another independent username sweep for corroboration",),
        ("OPSEC: probes platform endpoints", SETTLED),
        (HOST_API,),
    ),
    "username_to_deepfind": _g(
        "Run a categorized profile-presence sweep for a username (DeepFind).",
        ("Username node with a handle value",),
        ("SocialAccount nodes plus a categorized presence record (HAS_RECORD)",),
        ("presence results grouped by category (social, gaming, forums…)",),
        ("OPSEC: probes platform endpoints", SETTLED),
        (HOST_API,),
    ),
    "username_to_socialscan": _g(
        "Get SocialScan taken/available/unknown signals for a username across platforms.",
        ("Username node with a handle value",),
        ("SocialAccount nodes for taken handles plus a sweep record (HAS_RECORD)",),
        ("distinguishing taken vs available handles", "a registration-signal view rather than profile extraction"),
        ("OPSEC: probes platform endpoints", "available/unknown is not evidence the subject lacks an account under another handle", SETTLED),
        (HOST_API,),
    ),
    "username_to_socials_sherlock": _g(
        "Find social accounts for a username with Sherlock run locally in the container (subprocess).",
        ("Username node with a handle value",),
        ("SocialAccount nodes with HAS_SOCIAL_ACCOUNT edges",),
        ("a Sherlock sweep when the host-side username_to_sherlock path is unavailable",),
        ("OPSEC: probes platform endpoints", "duplicating username_to_sherlock results — pick one Sherlock path per handle", SETTLED),
        (),
    ),
    "username_to_socials_maigret": _g(
        "Find social accounts for a username with Maigret run locally in the container (subprocess).",
        ("Username node with a handle value",),
        ("SocialAccount nodes with HAS_SOCIAL_ACCOUNT edges",),
        ("a Maigret sweep when the host-side username_to_maigret path is unavailable",),
        ("OPSEC: probes platform endpoints", "duplicating username_to_maigret results — pick one Maigret path per handle", SETTLED),
        (),
    ),
    "username_to_bluesky": _g(
        "Fetch a Bluesky profile and posts for a handle via the public ATProto API.",
        ("Username node with a Bluesky handle",),
        ("SocialAccount node (HAS_ACCOUNT/HAS_PROFILE) with bio, counts, and post data",),
        ("the subject's Bluesky presence is the goal", "a handle was found on Bluesky and profile detail is needed"),
        ("OPSEC: fetches the target's profile (platform-visible)", "the handle is not a Bluesky handle", SETTLED),
        (HOST_API,),
    ),
    "username_to_instagram": _g(
        "Fetch a public Instagram profile (bio, counts, posts) for a handle.",
        ("Username node with an Instagram handle",),
        ("SocialAccount node with bio, follower/post counts, profile photo",),
        ("Instagram profile detail/photo for a known handle",),
        ("OPSEC: fetches the target's profile via real-Chrome public-profile access", "the account is private — only public data returns", SETTLED),
        (HOST_API,),
    ),
    "username_to_tiktok": _g(
        "Fetch a public TikTok profile (bio, counts, videos) for a handle.",
        ("Username node with a TikTok handle",),
        ("SocialAccount node with bio, counts, and video data",),
        ("TikTok profile detail for a known handle",),
        ("OPSEC: fetches the target's profile", "the account is private", SETTLED),
        (HOST_API,),
    ),
    "username_to_x": _g(
        "Fetch a public X profile (bio, counts, recent posts) for a handle.",
        ("Username node with an X handle",),
        ("SocialAccount node with bio, counts, and recent posts",),
        ("X profile detail for a known handle",),
        ("OPSEC: fetches the target's profile", "the account is protected/suspended", SETTLED),
        (HOST_API,),
    ),
    "username_to_github_emails": _g(
        "Get published emails and profile data for a GitHub login (public GitHub API).",
        ("Username node with a GitHub login",),
        ("Email nodes (HAS_EMAIL) from profile/commit data plus the GitHub SocialAccount (HAS_PROFILE)",),
        ("attributing a GitHub handle to an email/person", "developer-identity pivots"),
        ("the user publishes no email and commits use noreply addresses — returns profile only", SETTLED),
        (HOST_API,),
    ),
})

GUIDANCE.update({
    # --- Website ---
    "website_to_domain": _g(
        "Extract the domain from a website URL by local parsing.",
        ("Website node with a URL",),
        ("Domain node with HAS_DOMAIN edge",),
        ("pivoting from a website to domain enrichment",),
        (SETTLED,),
        (),
    ),
    "website_to_text": _g(
        "Extract the visible text of a web page.",
        ("Website node with a URL",),
        ("Phrase node with the page text (HAS_INNER_TEXT)",),
        ("reading page content into the graph for analysis/search",),
        ("OPSEC: fetches the target page", "the page is JS-rendered and text extraction returns little — website_to_evidence captures rendered pages", SETTLED),
        (),
    ),
    "website_to_links": _g(
        "Crawl a website's pages to extract internal/external links and their domains.",
        ("Website node with a URL",),
        ("Website nodes for linked pages (LINKS_TO) grouped by domain (BELONGS_TO_DOMAIN)",),
        ("mapping a site's link structure and outbound references", "finding related properties a site links to"),
        ("OPSEC: crawls the target site", "deep content extraction is needed — this maps links, not content", SETTLED),
        (),
    ),
    "website_to_crawler": _g(
        "Crawl a website (ReconCrawl) extracting contact emails and phone numbers found on its pages.",
        ("Website node with a URL",),
        ("Email and Phone nodes extracted from crawled pages (HAS_EMAIL, HAS_PHONE)",),
        ("harvesting contact identifiers a site publishes", "attributing a site to people via published contacts"),
        ("OPSEC: crawls the target site", "the site publishes no contacts", SETTLED),
        (),
    ),
    "tech_detect": _g(
        "Detect web technologies on a website via httpx/Wappalyzer fingerprinting.",
        ("Website node with a URL",),
        ("Technology nodes (name, version, category) with USES_TECHNOLOGY edges",),
        ("fingerprinting a site's stack (CMS, frameworks, analytics)", "linking sites that share a distinctive stack"),
        ("OPSEC: fetches and fingerprints the target site", SETTLED),
        (),
    ),
    "website_to_webtrackers": _g(
        "Identify third-party trackers loaded by a web page.",
        ("Website node with a URL",),
        ("WebTracker nodes (company, purpose, data collected) with HAS_TRACKER edges",),
        ("attribution via shared tracker/analytics IDs", "privacy/tracker analysis of a site"),
        ("OPSEC: loads the target page and observes its trackers", SETTLED),
        (),
    ),
    "website_to_subdomains": _g(
        "Find subdomains of a website's domain via the c99.nl scan API.",
        ("Website node with a URL/domain",),
        ("Website nodes for subdomain hosts (IS_SUBDOMAIN)",),
        ("subdomain discovery from a website seed", "a second subdomain source beside CT data"),
        ("domain_to_subdomains (keyless CT) already covered it", SETTLED),
        ("C99_API_KEY vault key configured",),
    ),
    "website_to_evidence": _g(
        "Capture a web page as evidence: hashed HTML plus a screenshot.",
        ("Website node with a URL (or url param)",),
        ("Document evidence record (HAS_RECORD) with HTML hash and screenshot reference",),
        ("preserving a page's state for the case file", "documenting content that may change or disappear"),
        ("OPSEC: visits and captures the target page (visible in target logs)", "bulk crawling is needed — this captures one page as evidence", SETTLED),
        (HOST_API,),
    ),
    # --- Document / Image ---
    "document_to_exif": _g(
        "Extract file metadata with ExifTool (camera make/model/serial, timestamps, GPS, author, software) and record thumbnail-hash/serial pivots.",
        ("Document node whose source_url points at an image/document file, or a file_path param",),
        ("metadata Document (HAS_METADATA)", "Location node when GPS coordinates are present (TAKEN_AT)", "thumbnail perceptual hash + camera-serial search pivots"),
        ("a photo/file's origin, device, time, or place is the goal", "serial-number pivots to other files from the same camera"),
        ("the document is a text record with no file behind it", "expecting metadata to survive platform recompression — social platforms strip EXIF", SETTLED),
        (HOST_API,),
    ),
    "document_to_obituary": _g(
        "Parse obituary/memorial text into family structure: survivors, predeceased, survivor locations, maiden-name inference.",
        ("Document node whose description holds obituary or memorial biography text", "poi_name param when the POI appears in the obituary (enables POI-relative labels)"),
        ("Individual nodes for the deceased and relatives with stated/inferred RELATED_TO edges (inferred edges flagged for review)",),
        ("an obituary text is already captured and family fan-out is needed", "sibling/child/nephew structure from 'survived by' text"),
        ("no obituary text exists yet — fetch one first (individual_to_legacy / individual_to_findagrave)", "treating inferred kinship as stated fact", SETTLED),
        (HOST_API,),
    ),
    "document_to_reverse_image": _g(
        "Run reverse-image provenance searches (Lens/Yandex/TinEye) for an image document/URL.",
        ("Document node with an image source_url, or an image_url param",),
        ("Website source pages (FOUND_ON) plus a provenance record (HAS_RECORD)",),
        ("finding where an image appears online", "verifying an image's origin or subject context"),
        ("OPSEC: the image is disclosed to reverse-image engines (standard posture)", "the image is a generic/stock image — results will be noise", SETTLED),
        (HOST_API,),
    ),
    "image_to_yandex": _g(
        "Run Yandex reverse-image search for an Image node: source pages and similar matches.",
        ("Image node with a URL/local capture",),
        ("Website source pages (FOUND_ON) and similar-match records", "incomplete outcome with sources_checked when Yandex returns nothing usable"),
        ("provenance/identity context for a collected image", "finding other pages using the same photo"),
        ("OPSEC: the image is uploaded to Yandex (standard posture)", "the image is a screenshot/diagram with no web footprint", SETTLED),
        (HOST_API,),
    ),
    # --- Crypto ---
    "cryptowallet_to_transactions": _g(
        "List an Ethereum wallet's transactions via Etherscan.",
        ("CryptoWallet node with an ETH address",),
        ("CryptoWalletTransaction nodes (hash, value, amount_usd, timestamp, counterparty, gas, confirmations)",),
        ("tracing a wallet's transaction history and counterparties", "dating wallet activity"),
        ("the wallet is not Ethereum/EVM — Etherscan covers ETH", "expecting identity attribution from chain data alone", SETTLED),
        ("ETHERSCAN_API_KEY vault key configured",),
    ),
    "cryptowallet_to_nfts": _g(
        "List NFTs held by an Ethereum wallet via Etherscan.",
        ("CryptoWallet node with an ETH address",),
        ("CryptoNFT nodes (contract, token_id, collection, metadata/image URLs) with OWNS edges",),
        ("profiling a wallet's NFT holdings", "collection/community affiliation signals"),
        ("the wallet is not Ethereum/EVM", SETTLED),
        ("ETHERSCAN_API_KEY vault key configured",),
    ),
    # --- CourtCase synthesis ---
    "courtcase_to_flm_docket": _g(
        "Summarize a court case's docket with the local LLM (host fetches MyCase case detail).",
        ("CourtCase node (from individual_to_mycase) with case_number/url",),
        ("Document docket summary (HAS_SUMMARY)",),
        ("a readable summary of a case's docket events", "triage of many cases"),
        ("the case has no MyCase detail to fetch", "treating the LLM summary as the record — verify against the docket for filings/dates", SETTLED),
        (HOST_API, "local FLM service reachable"),
    ),
    "courtcase_to_flm_docs": _g(
        "Summarize a court case's documents with the local LLM (host fetches MyCase documents).",
        ("CourtCase node (from individual_to_mycase) with documents available",),
        ("Document summary of case documents (HAS_SUMMARY)",),
        ("extracting parties, addresses, and facts buried in filings", "dissolution detail (children, property) from documents"),
        ("the case has no accessible documents", "treating the LLM summary as the record", SETTLED),
        (HOST_API, "local FLM service reachable"),
    ),
    # --- External automation ---
    "n8n_connector": _g(
        "Send an entity to an investigator-configured n8n webhook workflow and ingest its response.",
        ("any node (Any input)", "webhook_url param pointing at an n8n workflow ending in Respond to Webhook"),
        ("nodes/data returned by the workflow response",),
        ("custom investigator-built automation that no built-in enricher covers",),
        ("a built-in enricher already does the job", "the workflow's behavior/OPSEC is unreviewed — posture depends entirely on the workflow", SETTLED),
        ("n8n workflow configured with a Webhook trigger + Respond to Webhook",),
    ),
})


def _derived_prerequisites(meta: Optional[Dict[str, Any]]) -> List[str]:
    """Vault-key prerequisites derived from registry params schema.

    Args:
        meta: Registry metadata dict, or None.

    Returns:
        Prerequisite strings for each vaultSecret param.
    """
    derived: List[str] = []
    for param in (meta or {}).get("params_schema") or []:
        if not isinstance(param, dict):
            continue
        name = param.get("name") or ""
        if not name:
            continue
        if param.get("type") == "vaultSecret":
            if param.get("required", True):
                derived.append(f"{name} vault key configured")
            else:
                derived.append(f"{name} vault key (optional; improves results)")
        elif param.get("required"):
            default = param.get("default")
            if default not in (None, ""):
                derived.append(f"{name} param (defaults to {default})")
            else:
                derived.append(f"{name} param supplied at launch")
    return derived


def guidance_for(
    enricher_name: str, meta: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Return full structured guidance for one enricher.

    Curated text comes from :data:`GUIDANCE`; input/output node
    types, category, description, and vault-key prerequisites are
    merged from registry metadata so they cannot drift from the
    enricher class. Unknown names return an unreviewed fallback
    built from metadata alone — the coverage test keeps registry
    enrichers out of that fallback.

    Args:
        enricher_name: Registry name of the enricher.
        meta: Registry metadata dict for the enricher, when the
            caller has it (catalog/chat paths do).

    Returns:
        JSON-safe guidance dict (see module docstring for fields).
    """
    meta = meta or {}
    inputs = meta.get("inputs") or {}
    outputs = meta.get("outputs") or {}
    input_type = str(inputs.get("type") or "Any")
    output_type = str(outputs.get("type") or "Any")
    posture = posture_for(enricher_name)
    entry = GUIDANCE.get(enricher_name)
    if entry is None:
        purpose = str(meta.get("description") or "").strip() or (
            "Run the registered enricher on the supplied graph entity."
        )
        return {
            "name": enricher_name,
            "reviewed": False,
            "purpose": purpose,
            "category": meta.get("category"),
            "input_type": input_type,
            "output_type": output_type,
            "required_inputs": {
                "node_type": input_type,
                "identifier_requirements": [
                    f"a {input_type} node with its identifying value set"
                ],
            },
            "expected_outputs": {
                "node_type": output_type,
                "key_data": [
                    f"{output_type} nodes/data per the enricher output schema"
                ],
            },
            "when_to_use": [
                "the investigator's goal matches the registry description"
            ],
            "when_not_to_use": [
                "guidance is not yet curated for this enricher — "
                "verify behavior from the registry description "
                "before running",
                SETTLED,
            ],
            "prerequisites": _derived_prerequisites(meta),
            "posture": posture["posture"],
            "posture_rationale": posture["rationale"],
        }
    purpose, requires, returns, use_when, avoid_when, prerequisites = entry
    merged_prereqs = list(prerequisites)
    for derived in _derived_prerequisites(meta):
        # Curated entries already name their required keys; avoid
        # duplicating the same key with derived wording.
        key_name = derived.split(" vault key")[0]
        if not any(key_name in existing for existing in merged_prereqs):
            merged_prereqs.append(derived)
    return {
        "name": enricher_name,
        "reviewed": True,
        "purpose": purpose,
        "category": meta.get("category"),
        "input_type": input_type,
        "output_type": output_type,
        "required_inputs": {
            "node_type": input_type,
            "identifier_requirements": list(requires),
        },
        "expected_outputs": {
            "node_type": output_type,
            "key_data": list(returns),
        },
        "when_to_use": list(use_when),
        "when_not_to_use": list(avoid_when),
        "prerequisites": merged_prereqs,
        "posture": posture["posture"],
        "posture_rationale": posture["rationale"],
    }


def compact_index_entry(meta: Dict[str, Any]) -> Dict[str, Any]:
    """Compact selection-index entry for one enricher.

    The chat ``list_enrichers`` tool returns these for every
    matching enricher (no truncation): enough to select by fit —
    purpose, input/output types, posture, key requirement — with
    full guidance available per tool via ``get_enricher_guidance``.

    Args:
        meta: Registry metadata dict.

    Returns:
        Compact index dict.
    """
    name = str(meta.get("name") or "")
    guidance = guidance_for(name, meta)
    required_keys = [
        str(p.get("name"))
        for p in meta.get("params_schema") or []
        if isinstance(p, dict)
        and p.get("type") == "vaultSecret"
        and p.get("required", True)
        and p.get("name")
    ]
    return {
        "name": name,
        "category": meta.get("category"),
        "input_type": guidance["input_type"],
        "output_type": guidance["output_type"],
        "purpose": guidance["purpose"],
        "posture": guidance["posture"],
        "requires_key": bool(required_keys),
        "required_keys": required_keys,
    }


def unguided_enrichers(registered_names) -> List[str]:
    """List registered enrichers missing curated guidance.

    Args:
        registered_names: Iterable of registry enricher names.

    Returns:
        Sorted names with no curated guidance entry.
    """
    return sorted(name for name in registered_names if name not in GUIDANCE)
