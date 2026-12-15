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
    "target (executed pairs never re-run on identical inputs; "
    "a new surname variant re-eligibles name-searching tools)"
)
VARIANTS = (
    "surname variants on the node (alternate_surnames / "
    "name_variants) are searched too — records under a "
    "maiden/married/former surname are pooled and gated"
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
        ("you only need the ASN's identity, not its prefixes — asn_to_cidrs adds range data only", "expecting live hosts — prefixes are announced ranges; cidr_to_ips + ip_to_ports find what is actually there", SETTLED),
        ("PDCP_API_KEY vault key configured",),
    ),
        "cidr_to_ips": _g(
        "Expand a CIDR prefix into its individual IP addresses (MAPCIDR).",
        ("CIDR node with a network value",),
        ("Ip nodes for addresses in the prefix",),
        ("enumerating hosts in a small prefix for follow-up IP enrichment (geolocation, ASN, ports)", "expanding an ASN's prefixes (asn_to_cidrs) into concrete addresses to triage"),
        ("the prefix is large (a /16 or bigger yields thousands of nodes and floods the graph)", "you need live-host discovery — this enumerates addresses, it does not probe them; ip_to_ports probes", SETTLED),
        (),
    ),
        "domain_to_asn": _g(
        "Resolve a domain to the autonomous system hosting it (ASNMAP via PDCP).",
        ("Domain node",),
        ("ASN node (asn_str, number, name, country) with HOSTED_IN edge",),
        ("attributing a domain's infrastructure to a network operator (ASN name/number/country)", "pivoting from a domain to ASN-level expansion (asn_to_cidrs) to scope the operator's prefixes"),
        ("you need the domain's IP addresses themselves — use domain_to_ip/domain_to_dns", "the domain is CDN-fronted — the ASN names the CDN, not the origin host's operator", SETTLED),
        ("PDCP_API_KEY vault key configured",),
    ),
        "domain_to_dns": _g(
        "Resolve a domain's A/AAAA records with dnsx (PDCP-backed).",
        ("Domain node",),
        ("Ip nodes with RESOLVES_TO edges",),
        ("getting current A/AAAA answers (including IPv6 when requested) before IP enrichment", "confirming which addresses a domain resolves to right now, e.g. after a suspected infrastructure move"),
        ("you need historical DNS — this returns current answers only; use WHOIS-history tools for ownership history", "you need non-address records (MX/TXT/CNAME detail beyond resolution) — this returns addresses, not a full zone dump", SETTLED),
        (),
    ),
        "domain_to_ip": _g(
        "Resolve a domain name to IP addresses via public DNS.",
        ("Domain node",),
        ("Ip nodes with RESOLVES_TO edges",),
        ("the basic domain-to-address pivot before IP enrichment (geolocation, ASN, ports)", "confirming a domain resolves at all before website/TLS work"),
        ("you need record-level detail beyond addresses (MX/TXT/SPF are not returned)", "you need IPv6-specific or PDCP-backed resolution — domain_to_dns covers A/AAAA via dnsx", "the domain is behind a CDN and you need origin infrastructure — resolution returns CDN edge addresses", SETTLED),
        (),
    ),
        "domain_to_root_domain": _g(
        "Reduce a subdomain to its root (registrable) domain by local parsing.",
        ("Domain node (subdomain)",),
        ("Domain node for the root domain with HAS_SUBDOMAIN edge",),
        ("normalizing a subdomain to its registrable root before WHOIS, subdomain enumeration, or history work", "collapsing several subdomain nodes to one root so domain tools run once instead of per-subdomain"),
        ("the node already is the root domain — the run adds nothing", "you need the subdomain's own hosting facts (its IP/TLS may differ from the root's) — enrich the subdomain directly", SETTLED),
        (),
    ),
        "domain_to_subdomains": _g(
        "Find subdomains of a domain from certificate-transparency data (crt.sh).",
        ("Domain node (root domain works best)",),
        ("Domain nodes for discovered subdomains with HAS_SUBDOMAIN edges",),
        ("mapping a target's subdomain surface passively from certificate-transparency data", "finding forgotten hosts (dev, staging, mail) before website enrichment"),
        ("you need subdomains with no certificate history — CT data cannot see hosts that never had a public certificate", "expecting live-host confirmation — CT names may be stale; resolve/website-check before treating a host as active", SETTLED),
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
        ("tracing past owners/contacts of a domain via Whoxy historical WHOIS", "finding domains that shared historical registration data (same email/phone/address)"),
        ("current registration facts suffice — domain_to_whois is keyless and answers current-state questions", "expecting complete history — Whoxy coverage has gaps, especially for privacy-shielded periods", SETTLED),
        ("WHOXY_API_KEY vault key configured",),
    ),
        "domain_to_whois_history": _g(
        "Retrieve WHOIS history records (registrants, registrars, contacts) via WhoisXML.",
        ("Domain node",),
        ("Whois nodes per historical record with REGISTERED_BY/HAS_EMAIL links",),
        ("building a domain ownership timeline from WhoisXML historical records", "pivoting on historical registrant emails/organizations to related domains"),
        ("Whoxy history (domain_to_history) already covered the domain and nothing new is expected", "the domain is newly registered — history will be a single record; domain_to_whois suffices", SETTLED),
        ("WHOISXML_API_KEY vault key configured",),
    ),
        "ip_to_asn": _g(
        "Resolve an IP address to its autonomous system (ASNMAP via PDCP).",
        ("Ip node with an address",),
        ("ASN node with BELONGS_TO edge",),
        ("attributing an IP to its network operator (ASN name/number/country)", "pivoting from an IP to ASN prefix expansion (asn_to_cidrs) for infrastructure scoping"),
        ("you need geolocation/ISP only — ip_to_infos is keyless and covers that", "the IP is a CDN/anycast address — the ASN names the CDN, not the origin operator", SETTLED),
        ("PDCP_API_KEY vault key configured",),
    ),
        "ip_to_domain": _g(
        "Find domain names for an IP via reverse DNS (PTR) and certificate-transparency data.",
        ("Ip node with an address",),
        ("Domain nodes with REVERSE_RESOLVES_TO edges",),
        ("identifying hostnames pointed at an IP via reverse DNS (PTR) and certificate-transparency data", "pivoting from infrastructure back to named domains for WHOIS/website work"),
        ("the IP is shared hosting/CDN space — results name unrelated tenants and must not be attributed to the subject", "expecting completeness — PTR records are operator-controlled and often absent or generic", SETTLED),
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
        ("triaging whether an IP looks like VPN/proxy/fraud infrastructure (Scamalytics risk score)", "adding a risk signal to an infrastructure picture before trusting IP-based attribution"),
        ("you need identity attribution — a risk score identifies nobody", "treating the score as proof of wrongdoing — it is a reputation signal with false positives on shared/VPN egress", SETTLED),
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
        ("mapping an organization's network footprint (ASNs registered to it)", "pivoting from an org to its prefixes (asn_to_cidrs) and then to IP-level work"),
        ("the organization operates no ASN (most small orgs do not) — expect an empty result", "the org name is generic — ASN registrations may belong to namesakes", SETTLED),
        ("PDCP_API_KEY vault key configured",),
    ),
        "org_to_domains": _g(
        "Find domains registered by an organization via reverse WHOIS (Whoxy).",
        ("Organization node with a name",),
        ("Domain nodes (HAS_REGISTERED_DOMAIN) plus registrant email/phone/address links",),
        ("enumerating an organization's domain footprint via reverse WHOIS (Whoxy)", "pivoting from an org to its web properties and registrant contacts"),
        ("the org name is generic — reverse WHOIS will mix in namesakes; verify registrant details", "the org registers under privacy protection — ownership will be shielded and results thin", SETTLED),
        ("WHOXY_API_KEY vault key configured",),
    ),
        "org_to_infos": _g(
        "Enrich an organization from France's SIRENE registry (SIREN/SIRET, activity, HQ address, officers).",
        ("Organization node with a French company name or SIREN",),
        ("the Organization node enriched with SIRENE fields", "headquarters Location and leader (dirigeants) links"),
        ("the organization is French and SIRENE registry facts (SIREN/SIRET, activity, HQ, officers) are needed", "identifying a French company's officers as person pivots"),
        ("the organization is not French — SIRENE covers France only", "a name-only match is ambiguous — verify SIREN/activity against known facts before trusting HQ/officer links", SETTLED),
        (),
    ),
        "domain_to_dummy": _g(
        "Test fixture: fabricates a dummy subdomain and email for a domain. Produces synthetic data only.",
        ("Domain node",),
        ("synthetic Domain (sub.<domain>) and Email (<domain>@domain.com) nodes",),
        ("testing graph rendering, SSE incremental updates, or enricher plumbing with throwaway synthetic nodes", "verifying UI behavior on a disposable sketch without touching real data"),
        ("any real investigation — output is fabricated (sub.<domain>, <domain>@domain.com) and must never be treated as evidence", "a live sketch whose graph will be exported or cited — synthetic nodes would contaminate the record", SETTLED),
        (),
    ),
        "ip_to_dummy_domains": _g(
        "Test fixture: fabricates dummy domains for an IP to exercise incremental graph updates.",
        ("Ip node",),
        ("synthetic Domain nodes with HOSTS edges",),
        ("testing SSE incremental graph updates with synthetic domain nodes", "exercising graph layout/declutter behavior on throwaway data"),
        ("any real investigation — output is fabricated and must never be cited", "a sketch that will be exported — synthetic nodes would pollute the export", SETTLED),
        (),
    ),
    # --- Breach / leak / infostealer datasets ---
        "domain_to_dehashed": _g(
        "Search DeHashed breach data for records tied to a domain.",
        ("Domain node",),
        ("Individual nodes built from breach records (names, emails, phones, addresses) with CONNECTION_WITH edges",),
        ("finding people/accounts exposed under a domain in DeHashed breach data", "pivoting from a domain to named individuals in leak data (names, emails, phones, addresses)"),
        ("expecting current contact data — breach records are historical snapshots", "the domain is a mass-mail provider — records would describe the provider's user base, not the subject", SETTLED),
        ("DEHASHED_API_KEY vault key configured",),
    ),
        "email_to_breaches": _g(
        "List known breaches containing an email via Have I Been Pwned's API.",
        ("Email node with a full address",),
        ("breach records (FOUND_IN_BREACH) naming each breach the email appears in",),
        ("confirming breach exposure with the canonical HIBP dataset (per-breach list)", "dating when an address first appeared in leaks to bound account age"),
        ("you need paste exposure too — email_to_hibp covers breaches + pastes keylessly", "expecting breach contents — HIBP names breaches, it does not return leaked passwords/data", SETTLED),
        ("HIBP_API_KEY vault key configured",),
    ),
        "email_to_hibp": _g(
        "Check an email's breach and paste exposure via HIBP unified search (no key).",
        ("Email node with a full address",),
        ("Document breach/paste report (HAS_BREACH_REPORT)",),
        ("a keyless breach-exposure check (breaches + pastes in one unified report)", "paste sightings alongside breaches when paste exposure matters"),
        ("you need the structured per-breach list from the official API — email_to_breaches", "treating 'no breach found' as proof of no exposure — HIBP covers known breaches only", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
        "email_to_xposedornot": _g(
        "Check an email's breach exposure via XposedOrNot.",
        ("Email node with a full address",),
        ("Document breach report (HAS_BREACH_REPORT)",),
        ("a second independent breach-exposure source (XposedOrNot) to corroborate HIBP", "checking exposure when HIBP coverage is in doubt for a breach"),
        ("a single breach source already settled the question and no corroboration is needed", "expecting breach contents — exposure listing only, no leaked data returned", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
        "email_to_intelligence": _g(
        "Search DeHashed breach data for records tied to an email address.",
        ("Email node with a full address",),
        ("Individual nodes from breach records (names, phones, addresses, usernames)",),
        ("attributing an email to a person via DeHashed breach records", "finding other identifiers (names, phones, addresses, usernames) that co-occur with the email in leaks"),
        ("treating breach-record fields as verified current facts — they are historical snapshots, often years old", "the email is a role/shared address — breach records will mix several people's data", SETTLED),
        ("DEHASHED_API_KEY vault key configured",),
    ),
        "ip_to_intelligence": _g(
        "Search DeHashed breach data for records tied to an IP address.",
        ("Ip node with an address",),
        ("Individual nodes from breach records mentioning the IP",),
        ("finding accounts/people associated with an IP in DeHashed leak data", "attributing infrastructure to a person when breach records tie the IP to named accounts"),
        ("the IP is dynamic/shared (residential DHCP, carrier NAT) — breach mentions may belong to other subscribers", "treating leak-record associations as current — records are historical snapshots", SETTLED),
        ("DEHASHED_API_KEY vault key configured",),
    ),
        "username_to_dehashed": _g(
        "Search DeHashed breach data for records tied to a username.",
        ("Username node with a handle value",),
        ("Individual nodes from breach records (emails, names, addresses)",),
        ("attributing a handle to a person via DeHashed breach records", "finding emails/names that co-occur with the handle in leaks"),
        ("the handle is a common word — breach hits will mix many people; corroborate before attributing", "treating breach-record fields as verified current facts — historical snapshots", SETTLED),
        ("DEHASHED_API_KEY vault key configured",),
    ),
        "email_to_device_hudsonrock": _g(
        "Look up infostealer-infected devices associated with an email (Hudson Rock).",
        ("Email node with a full address",),
        ("Device nodes (OS, IPs, first/last seen) with ASSOCIATED_WITH_DEVICE edges",),
        ("checking whether an email appears in Hudson Rock infostealer logs", "device/IP pivots (OS, first/last seen) from stealer data"),
        ("expecting credential contents — this returns device association metadata", "treating a stealer association as proof the subject owns the device — logs mix victims and shared machines", SETTLED),
        (),
    ),
        "phone_to_device_hudsonrock": _g(
        "Look up infostealer-infected devices associated with a phone number (Hudson Rock).",
        ("Phone node with a full number",),
        ("Device nodes with ASSOCIATED_WITH_DEVICE edges",),
        ("checking whether a number appears in Hudson Rock infostealer-log device associations", "device/IP pivots (OS, first/last seen) from stealer data for a subject's number"),
        ("the number is masked/partial — stealer lookup needs the full number", "expecting credential contents — this returns device association metadata, not passwords", SETTLED),
        (),
    ),
        "username_to_device_hudsonrock": _g(
        "Look up infostealer-infected devices associated with a username (Hudson Rock).",
        ("Username node with a handle value",),
        ("Device nodes with ASSOCIATED_WITH_DEVICE edges",),
        ("checking stealer-log device association for a handle (Hudson Rock)", "device/IP pivots when a username appears in infostealer data"),
        ("the handle is generic — device hits may belong to namesakes", "expecting credential contents — device metadata only", SETTLED),
        (),
    ),
    # --- Email identity / account discovery ---
        "email_to_domain": _g(
        "Extract the domain part of an email address by local parsing.",
        ("Email node",),
        ("Domain node with HAS_DOMAIN edge",),
        ("pivoting from an email to domain enrichment (WHOIS, subdomains, history) for a custom-domain address", "grouping several emails under their owning domain before domain work"),
        ("the domain is a mass-mail provider (gmail.com etc.) and domain enrichment would describe the provider, not the subject", "the address is a role account at a third-party domain — the pivot describes the organization, not a person", SETTLED),
        (),
    ),
        "email_to_username": _g(
        "Extract the local-part username from an email address by local parsing.",
        ("Email node",),
        ("Username node with HAS_USERNAME edge",),
        ("seeding username sweeps (Sherlock/Maigret/Blackbird) from an email's local part", "testing whether the subject reuses their email handle across platforms"),
        ("the local part is a role address (info@, admin@) — sweeps would chase the role, not a person", "the local part is a full legal name with dots/numbers — sweeps may still work but expect namesake noise; verify hits per platform", SETTLED),
        (),
    ),
        "email_to_domains": _g(
        "Find domains registered with an email address via reverse WHOIS (Whoxy).",
        ("Email node with a full address",),
        ("Domain nodes (HAS_REGISTERED_DOMAIN) plus registrant phone/address/org links",),
        ("finding web properties a person registered with this email (reverse WHOIS)", "pivoting from an email to owned domains, then to their WHOIS/subdomain/website enrichment"),
        ("the email is a privacy-proxy or role address — results describe the proxy/role, not the subject", "the address is a mass-mail account never used for registrations — expect an empty result, not a failure", SETTLED),
        ("WHOXY_API_KEY vault key configured",),
    ),
        "email_to_gravatar": _g(
        "Look up the Gravatar profile/avatar for an email by MD5 hash.",
        ("Email node with a full address",),
        ("Gravatar node (exists, avatar URLs, display name, location, about-me) with HAS_GRAVATAR edge",),
        ("getting a photo/name for an email cheaply via its Gravatar profile (MD5 lookup)", "confirming an address is a real person's mailbox before deeper email work"),
        ("expecting coverage — only Gravatar-registered addresses return a profile; absence proves nothing", "treating the Gravatar display name as verified identity — it is self-asserted", SETTLED),
        (),
    ),
    "email_to_emailrep": _g(
        "Get EmailRep reputation, age signals, and linked profiles for an email.",
        ("Email node with a full address",),
        ("reputation data (HAS_REPUTATION) plus linked profile Websites (REGISTERED_ON/HAS_ACCOUNT)",),
        ("assessing whether an email is established, disposable, or risky", "finding profiles EmailRep already links to the address"),
        ("the job ends incomplete when EmailRep sources are unchecked — read sources_checked before concluding", "treating reputation as identity — EmailRep scores the address, it does not name its owner", SETTLED),
        (),
    ),
        "email_to_behindtheemail": _g(
        "Find accounts, names, and locations tied to an email via BehindTheEmail.",
        ("Email node with a full address",),
        ("Website/profile links (REGISTERED_ON, HAS_PROFILE) with name/location signals",),
        ("attributing an email to accounts, names, and locations via BehindTheEmail", "a people-search-adjacent source for email owners when aggregators are thin"),
        ("treating returned names as verified identity without corroboration", "OPSEC posture is standard — a third-party address-intelligence service receives the subject's email", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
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
        ("enumerating sites where an email is registered, via registration/reset endpoint checks", "discovering accounts when breach/profile sources returned nothing for the address"),
        ("OPSEC matters — Holehe hits registration/reset endpoints and can trigger site-side actions and mail to the subject", "you cannot tolerate any chance of notifying the subject — prefer passive sources (breaches, Gravatar, EmailRep) first", "a registration-signal sweep already settled this (SocialScan/Blackbird) and no new sites are expected", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
        "email_to_socialscan": _g(
        "Get SocialScan registration signals (taken/available/unknown) for an email.",
        ("Email node with a full address",),
        ("Document report plus profile/username links (HAS_PROFILE, HAS_USERNAME)",),
        ("a registration-signal sweep for an email (taken/available/unknown per platform)", "deriving candidate usernames from registration data for username sweeps"),
        ("OPSEC matters — SocialScan probes platforms for the target email (active posture)", "treating 'available' as evidence the subject has no account — they may use a different address/handle", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
        "email_to_zehef": _g(
        "Collect Gravatar/GitHub profiles, breaches, and pastes for an email via Zehef.",
        ("Email node with a full address",),
        ("profile Websites (HAS_PROFILE, REGISTERED_ON) and username links",),
        ("a combined profile + breach/paste sweep for an email in one run (Gravatar/GitHub profiles, breaches, pastes)", "deriving candidate usernames from linked profiles for follow-up sweeps"),
        ("OPSEC matters — Zehef performs account-existence checks against sites (active posture)", "a single-source check suffices — email_to_gravatar/email_to_hibp are narrower and passive", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
    "email_to_tps": _g(
        "Reverse-lookup an email's owner on TruePeopleSearch.",
        ("Email node with a full address",),
        ("Individual holder node(s) with HAS_EMAIL edges and temporal-relevance verdicts", "owner fan-out only for temporally overlapping holders"),
        ("attributing an unknown email to a person", "checking who else is associated with an address"),
        ("treating every associated person as a contact of the subject — shared/reassigned addresses produce holders, not associates", "the email is a role/shared mailbox — holders will be an organization's people, not one owner", SETTLED),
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
        ("naming a number's subscriber quickly via caller-ID (CNAM) records", "corroborating a TPS holder attribution with an independent name source"),
        ("expecting CNAM for mobile/VoIP numbers — coverage is landline-heavy and gaps end incomplete", "treating the CNAM name as the current holder without tenure checks — CNAM can lag reassignment", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
        "phone_to_carrier": _g(
        "Look up a phone number's carrier via Veriphone.",
        ("Phone node with a full number",),
        ("the Phone node enriched with carrier/country",),
        ("identifying the carrier for carrier-specific follow-up (Veriphone lookup)", "validating number metadata (carrier/country) before reverse lookups"),
        ("you need line type/validity detail — phone_to_validator covers more", "expecting the current carrier after porting — carrier data can lag number ports", SETTLED),
        ("VERIPHONE_API_KEY vault key configured",),
    ),
        "phone_to_validator": _g(
        "Validate a phone number and get carrier, line type, rate center, and complaint signals.",
        ("Phone node with a full number",),
        ("validation record on the Phone node (HAS_VALIDATION)",),
        ("checking whether a number is real, active, and what kind of line it is", "rate-center geography for a number when location context is needed"),
        ("you need the holder's identity — use phone_to_tps/phone_to_cnam", "treating validation as attribution — a valid line says nothing about who holds it", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
        "phone_to_phoneinfoga": _g(
        "Parse a phone number for country/format/carrier reference data (PhoneInfoga, host-side).",
        ("Phone node with a number",),
        ("the Phone node enriched with parsed country/format data",),
        ("normalizing and sanity-checking a number (country, format, carrier reference) before reverse lookups", "confirming a number parses as a valid line in its numbering plan"),
        ("expecting holder identity or search results — this is parsing/reference data only; phone_to_tps/phone_to_cnam identify holders", "the number is partial — parsing needs a complete number", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
        "phone_to_infos": _g(
        "Check whether a phone number is registered on Amazon, Snapchat, or Instagram (Ignorant modules).",
        ("Phone node with a valid number",),
        ("per-platform registration results for Amazon/Snapchat/Instagram",),
        ("checking whether a number is registered on Amazon, Snapchat, or Instagram (Ignorant modules)", "confirming a +33 (French) number's presence on those three platforms before platform-specific work"),
        ("the number is not French — the implementation hardcodes country code +33, so non-+33 numbers are checked incorrectly and results are meaningless", "you need broad platform coverage — only Amazon/Snapchat/Instagram are probed", "OPSEC matters — registration checks probe the platforms for the target number (active posture)", SETTLED),
        (),
    ),
        "phone_to_oldphonebook": _g(
        "Find historic landline holders of a number by year in digitized phone directories (Library of Congress).",
        ("Phone node with a full landline number",),
        ("historic listing records (HAS_HISTORIC_LISTINGS) plus holder Individuals with LIVED_AT/LIVES_AT links",),
        ("tracing who held a landline in past decades via digitized phone directories", "historical address/holder research for older subjects or long-held family numbers"),
        ("the number is a modern mobile/VoIP line — directories predate them and return nothing", "expecting recent holders — directory vintages are historical; pair with TPS for current tenure", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
        "phone_to_variants": _g(
        "Search every punctuation format of a phone number across search engines.",
        ("Phone node with a full number",),
        ("Website result pages (FOUND_ON) plus a search report Document",),
        ("finding web mentions of a number written in any punctuation format (quoted-variant searches)", "catching listings, scams, or profiles that publish the number in a non-canonical format"),
        ("the number is partial — variants need all digits", "OPSEC posture is standard: searches run from the investigator's real Chrome, disclosing the number to search engines", "expecting holder identity — results are web pages to review, not an attribution", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
}

GUIDANCE.update({
    # --- People search (verification-gated) ---
    "individual_to_tps": _g(
        "Search TruePeopleSearch for a person's phones, emails, address history, relatives, and associates.",
        (NAME_SEED, LOCATION_HELPS, VARIANTS, "seed anchors (known addresses, prior cities, employment, birth data) when available — the verification gate checks candidates against them"),
        ("verified Individual record: phones, emails, dated address history, relatives/associates (restricted until promoted)", GATE_LEADS),
        ("the subject has little or no contact/family/address data", "the first broad identity sweep on a primary subject", "masked identifiers from other sources need completion", "a new surname variant was seeded or derived — the rerun searches the new surname"),
        ("the target is restricted or not yet promoted", SETTLED, "the seed is a bare common name with no location or anchors — seed anchors first to avoid wrong-person leads"),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
        "individual_to_thatsthem": _g(
        "Search ThatsThem for birth data, aliases, address history, family, and masked contact identifiers.",
        ("full name on the Individual node", "known city/state or address history on the node (strongly improves matching)"),
        ("verified Individual record with partial (masked) phones/emails stored as partial identifiers", "address history and family/associate candidates", "identity_verification evidence on the record; unverified or ambiguous candidates produce a leads Document and an incomplete job instead of graph fan-out"),
        ("a second independent people-search corroboration is needed", "partial (masked) identifiers are useful corroboration even before completion", "birth data or aliases are missing from TPS results"),
        ("the target is restricted or not yet promoted", "expecting full phone numbers — ThatsThem masks them; values are stored as partial identifiers for later completion", "the seed has no location/anchors — ambiguous candidates produce leads, not fan-out", SETTLED),
        ("target passes the enrichment gate (primary_subject or family_member with enrichment_allowed=true)", "host OSINT API (tps_project on the Kali box) reachable"),
    ),
        "individual_to_anywho": _g(
        "Search AnyWho for address history with years, relatives, and contact prefixes.",
        ("full name on the Individual node", "known city/state or address history on the node (strongly improves matching)"),
        ("verified Individual record: dated addresses (LIVES_AT/LIVED_AT), relatives, phone/email prefixes as partials", "identity_verification evidence on the record; unverified or ambiguous candidates produce a leads Document and an incomplete job instead of graph fan-out"),
        ("address chronology with year ranges is the goal — AnyWho dates residences", "relatives corroboration from an aggregator independent of TPS/ThatsThem", "phone/email prefixes as partial identifiers when full values are masked elsewhere"),
        ("the target is restricted or not yet promoted — the gate blocks enrichment", "expecting full phone numbers — AnyWho typically exposes prefixes only, stored as partials for later completion", "the seed is a bare common name with no location/anchors — leads-only outcome is likely", SETTLED),
        ("target passes the enrichment gate (primary_subject or family_member with enrichment_allowed=true)", "host OSINT API (tps_project on the Kali box) reachable"),
    ),
        "individual_to_ftn": _g(
        "Search FamilyTreeNow for a person's profile: relatives, associates, addresses, phones.",
        ("full name on the Individual node", "known city/state or address history on the node (strongly improves matching)"),
        ("verified Individual record with relatives/associates (RELATED_TO, ASSOCIATED_WITH) and address/phone data", "identity_verification evidence on the record; unverified or ambiguous candidates produce a leads Document and an incomplete job instead of graph fan-out"),
        ("family structure is the goal — FamilyTreeNow is strong on relatives and associates", "corroborating TPS family data with an independent aggregator", "finding associates (non-relatives) TPS did not surface"),
        ("the target is restricted or not yet promoted", "expecting verified relationships — candidates pass the same verification gate and unverified ones stay leads", "contact-data gaps only — TPS/ThatsThem are usually richer for phones/emails", SETTLED),
        ("target passes the enrichment gate (primary_subject or family_member with enrichment_allowed=true)", "host OSINT API (tps_project on the Kali box) reachable"),
    ),
        "individual_to_idcrawl": _g(
        "Search IDCrawl for a background record: relatives, addresses, and profile/username candidates.",
        ("full name on the Individual node", "known city/state or address history on the node (strongly improves matching)"),
        ("verified Individual record plus username/profile candidates (HAS_USERNAME, HAS_ACCOUNT)", "identity_verification evidence on the record; unverified or ambiguous candidates produce a leads Document and an incomplete job instead of graph fan-out"),
        ("username/profile discovery for a person is the goal — IDCrawl surfaces profile candidates", "a background-record sweep beyond contact data (relatives, addresses, profiles)", "seeding username sweeps (Sherlock/Maigret) with candidate handles"),
        ("the target is restricted or not yet promoted", "treating profile candidates as confirmed accounts — verify each handle with its platform enricher", "the seed lacks location/anchors — wrong-person leads are likely", SETTLED),
        ("target passes the enrichment gate (primary_subject or family_member with enrichment_allowed=true)", "host OSINT API (tps_project on the Kali box) reachable"),
    ),
        "individual_to_fastpeoplesearch": _g(
        "Search FastPeopleSearch for contact, address, and family data.",
        ("full name on the Individual node", "known city/state or address history on the node (strongly improves matching)"),
        ("verified Individual record: phones, emails, addresses, family/associates", "identity_verification evidence on the record; unverified or ambiguous candidates produce a leads Document and an incomplete job instead of graph fan-out"),
        ("another independent people-search source for corroboration of TPS/ThatsThem facts", "TPS/ThatsThem returned leads only and a different aggregator may verify against the anchors", "filling a specific gap (a phone, an address period) the first aggregators missed"),
        ("the target is restricted or not yet promoted", "treating its candidates as verified without the gate — unverified matches write leads only", "the same facts are already corroborated by 2+ aggregators and no gap remains", SETTLED),
        ("target passes the enrichment gate (primary_subject or family_member with enrichment_allowed=true)", "host OSINT API (tps_project on the Kali box) reachable"),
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
        (NAME_SEED, VARIANTS, "an Indiana tie (residence, prior residence, or known Indiana court geography)"),
        ("CourtCase nodes (case_number, court, filing_date, case_type, parties, charges, url) with INVOLVED_IN edges", "marriage/dissolution party links (MARRIED_TO, RELATED_TO) and children signals from dissolutions", "legal_name from court party entries", "surname variants derived from dissolution/marriage party entries (re-eligibles people searches)"),
        ("the person has any Indiana tie — MyCase is a top early tool for Indiana subjects", "dated addresses, marriages, divorces, or court parties would deepen the timeline", "the investigator asks about court records in Indiana", "a married/maiden surname is suspected but unconfirmed — a dissolution names the subject under it"),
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
        (NAME_SEED, VARIANTS, "an Indiana tie"),
        ("License nodes (license_number, issued_date, applicant_1, applicant_2, officiant) with HOLDS_LICENSE/MARRIED_TO edges", "legal_name evidence from license applicants", "surname variants: the subject's applicant surname (direct) and the spouse surname as inferred married name — both re-eligible people searches"),
        ("marriage history or a spouse's identity is needed for an Indiana subject", "maiden/married name resolution — the license adds the alternate surname as a variant and people searches then test it"),
        ("no Indiana tie — licenses are Indiana-issued only", "divorce detail is needed — dissolutions live in MyCase", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
    "individual_to_indiana_voter": _g(
        "Check Indiana voter registration via the official IndianaVoters portal (exact-match: name + full DOB + county); returns status, registration date, precinct/districts, and the registration residence address as tier-1 dated evidence.",
        (NAME_SEED, "a FULL birth_date already on the Individual node (birth year/month alone cannot run it)", "county of current registration in the graph (explicit county, seed address/city) or the county launch param", VARIANTS),
        ("Location residence-address node (REGISTERED_AT edge with registration-date valid_from, Active-status last_reported, is_current basis) feeding the current-address verdict", "voter_registration_* props on the subject (status, county, registration date, precinct)", "Document record with verification reasons and evidence SHA-256 (HAS_RECORD)"),
        ("verifying a current address for an Indiana subject whose full DOB is already seeded — an Active registration is dated official evidence that pairs with one aggregator/court hit to verify", "confirming registration status/county/precinct or that a registration sits under a former surname variant"),
        ("no full birth_date is seeded — the portal has no name-only or partial-DOB mode and birth dates are never guessed or brute-forced; seed it from a verified source first", "county of registration is unknown — exactly one county is submitted, never a sweep; a no-match may mean wrong county/name form, not non-registration", "expecting a name search or voter-roll browsing — the portal is an identity-gated self-lookup, and a registration address is not proof of current residence", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
        "individual_to_beacon": _g(
        "Find parcels a person owns via Beacon county parcel portals (name search).",
        ("full name on the Individual node", "a county/state context from the node's addresses when available"),
        ("Location parcel nodes (OWNS) with parcel photos/sketches when published (HAS_PHOTO, HAS_SKETCH)",),
        ("property ownership is the goal — parcels a person owns via Beacon county portals", "confirming a subject owns (vs rents) an address, and finding additional owned parcels"),
        ("the person's counties are not on Beacon portals — coverage is county-by-county", "the target is restricted or not yet promoted", "the name is common in that county — verify parcel owner details against known anchors", SETTLED),
        ("target passes the enrichment gate (primary_subject or family_member with enrichment_allowed=true)", "host OSINT API (tps_project on the Kali box) reachable"),
    ),
        "individual_to_indiana_parcel": _g(
            "Find Indiana parcels a person owns via DLGF Assessment Search (statewide, county-scoped) verified against the IGIO statewide parcel layer.",
            ("full name on the Individual node", "county param (name/code) or an unambiguous seed city such as Terre Haute -> Vigo", "surname variants are searched and pooled"),
            ("parcel Location nodes (OWNS) with owner/mailing/assessed value and evidence Documents (HAS_RECORD, SHA-256)", "wrong-person DLGF rows kept as leads Documents only"),
            ("property ownership in Indiana beyond Beacon county-portal coverage — DLGF covers all 92 counties", "independent official corroboration of a Beacon parcel (assessment roll + statewide GIS harvest, dated)"),
            ("no county is known — DLGF owner search is county-scoped and the run ends incomplete rather than guessing", "sale/transfer history is needed — DLGF sales disclosure is captcha-gated and Beacon transfers remain the route", "the surname is common in that county — rows not matching seed first+surname stay leads", SETTLED),
            ("target passes the enrichment gate (primary_subject or family_member with enrichment_allowed=true)",),
        ),
    "individual_to_records": _g(
        "Build a directory of official-source routes (court portals, registries, assessors, licensing, vital records) for the subject's jurisdiction.",
        ("full name on the Individual node", "jurisdiction signals from the node's graph locations (defaults to Indiana + federal + generic state routes)"),
        ("Document listing official sources with access/cost notes (HAS_RECORD)",),
        ("planning which official records to pull next for the subject's jurisdiction (court portals, registries, assessors, licensing, vital records)", "the investigator asks where records would come from for a jurisdiction"),
        ("expecting actual records — this routes to sources and fetches nothing", "the jurisdiction is unknown — routes default to Indiana + federal + generic state sources; seed locations first for precision", SETTLED),
        ("target passes the enrichment gate (primary_subject or family_member with enrichment_allowed=true)", "host OSINT API (tps_project on the Kali box) reachable"),
    ),
    "individual_to_registries": _g(
        "Search gift registries (The Knot, The Bump) for partner/event leads tied to a person.",
        (NAME_SEED, LOCATION_HELPS),
        ("registry records (HAS_RECORD) with partner/event Individuals (RELATED_TO)",),
        ("finding a spouse/partner or wedding/baby event context", "corroborating a relationship or life event"),
        ("expecting contact data — registries yield names, partners, and event dates/places", "the subject never used The Knot/The Bump — absence is not evidence about relationships", SETTLED),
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
        ("full name on the Individual node", "location hint when available (optional param)"),
        ("memorial record (HAS_MEMORIAL, BURIED_AT) with family-link Individuals and survivor data",),
        ("the person is deceased and burial/cemetery/family links are needed", "corroborating death facts and relatives from memorial family links and obituary survivors", "finding a spouse/parent memorial linked from the subject's memorial"),
        ("the person is known living — memorial search cannot help", "expecting contact data for living survivors beyond names/locations in the memorial text", "the death is recent or unmemorialized — no memorial may exist yet", SETTLED),
        ("target passes the enrichment gate (primary_subject or family_member with enrichment_allowed=true)", "host OSINT API (tps_project on the Kali box) reachable"),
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
        ("treating a validated candidate as the subject's address — a signal proves existence, not ownership", "the name is common — permutations collide with namesakes' real addresses; corroborate before use", SETTLED),
        (AUTH_INDIVIDUAL, HOST_API),
    ),
        "individual_to_domains": _g(
        "Find domains registered by a person via reverse WHOIS (Whoxy).",
        ("full name on the Individual node",),
        ("Domain nodes (HAS_REGISTERED_DOMAIN) plus registrant email/phone/address links",),
        ("finding web properties a person owns via reverse WHOIS (Whoxy)", "pivoting from a person to their domains, then to registrant emails/phones/addresses"),
        ("the name is common — reverse WHOIS mixes namesakes; verify registrant details against known anchors", "the subject registers under privacy protection — ownership will be shielded", SETTLED),
        ("target passes the enrichment gate (primary_subject or family_member with enrichment_allowed=true)", "WHOXY_API_KEY vault key configured"),
    ),
        "individual_to_organization": _g(
        "Find French organizations (SIRENE) associated with a person.",
        ("full name on the Individual node", "a French connection (person is a French company officer/entrepreneur)"),
        ("Organization nodes (WORKS_FOR) with SIRENE registry fields",),
        ("the subject is a French company officer/entrepreneur and their SIRENE-registered organizations are needed", "pivoting from a French subject to their companies' registry facts and HQ addresses"),
        ("the subject has no French business ties — SIRENE covers France only and returns nothing elsewhere", "US employer discovery is the goal — use people-search employment anchors and court/property records instead", SETTLED),
        ("target passes the enrichment gate (primary_subject or family_member with enrichment_allowed=true)",),
    ),
        "individual_to_photos": _g(
        "Collect, hash, and dedupe photos of a subject from graph-linked sources (Gravatar, GitHub, social profiles, memorials).",
        ("full name on the Individual node", "linked emails (Gravatar), usernames/social accounts (profile photos), or memorial evidence — unchecked sources end the job incomplete with named prerequisites"),
        ("Image nodes (HAS_IMAGE) with hashes and source provenance", "incomplete outcome listing sources_checked/unchecked and suggested_prerequisites when sources are missing"),
        ("a photo of the subject is needed (Gravatar, GitHub, social profiles, memorials)", "photo-based pivots (reverse image) are planned and need collected images first"),
        ("no emails/usernames/accounts/memorials are linked yet — run the suggested prerequisite enrichers first; unchecked sources end the job incomplete with named prerequisites", "treating a profile photo as identity proof — verify the account is the subject's before citing the image", SETTLED),
        ("target passes the enrichment gate (primary_subject or family_member with enrichment_allowed=true)", "host OSINT API (tps_project on the Kali box) reachable"),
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
        ("chronology questions ('where was X in 2012?') answered from dated graph facts", "spotting gaps in the subject's dated history to target collection"),
        ("the graph has almost no dated facts — collect address/court data first", "expecting inferred dates — undated facts are listed separately, never assigned invented dates", SETTLED),
        ("target passes the enrichment gate (primary_subject or family_member with enrichment_allowed=true)",),
    ),
        "individual_to_flm_summary": _g(
        "Retired: formerly wrote a free-form LLM narrative report; now closes incomplete and points at the LLM dossier tool (Build dossier).",
        ("Individual node (the name stays registered so run-ledger history resolves)",),
        ("no Document and no LLM call — an incomplete job outcome with the retirement reason",),
        ("never for new work — use Build dossier (build_dossier) for the citation-validated LLM dossier", "redirecting a narrative-report request to individual_to_dossier (deterministic) or Build dossier (LLM)"),
        ("any narrative-report goal — this enricher is retired and produces nothing (incomplete job with the retirement reason)", "expecting a Document — no LLM call is made and no output is written", SETTLED),
        ("target passes the enrichment gate (primary_subject or family_member with enrichment_allowed=true)",),
    ),
        "individual_to_merge": _g(
        "Resolve duplicate Individual nodes for a person via the entity-resolution pipeline (review-first merges).",
        ("Individual node with possible duplicates in the sketch",),
        ("canonical Individual after resolution; duplicates annotated merged_into with MERGED_INTO edges (never deleted)", "structured merge proposals for investigator approval when auto-merge criteria are not met"),
        ("duplicate person nodes are suspected and need entity-resolution", "merge candidates need resolution before dossier/family synthesis counts people twice"),
        ("expecting silent auto-merge — auto-merge requires same name + same birth month/year + corroborating identifier; everything else is a proposal for investigator approval", "the person has no duplicate candidates — the run adds nothing", "merging restricted duplicates into each other — restricted nodes merge into authorized people, never the reverse", SETTLED),
        ("target passes the enrichment gate (primary_subject or family_member with enrichment_allowed=true)", "host OSINT API (tps_project on the Kali box) reachable"),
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
        ("property ownership for a specific address (owner, parcel record) via Beacon county portals", "confirming who owns a subject's address, distinguishing owner-occupied from rented"),
        ("the county is not on a Beacon portal — coverage is county-by-county and the run ends without parcel data", "the address lacks a street component — parcel search needs a street address", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
        "location_to_indiana_parcel": _g(
            "Find the Indiana parcel record for an address via the IGIO statewide parcel layer plus DLGF assessment (owner, mailing, assessed value).",
            ("Location node with a street address (street only is sent; city/state/zip verified from the parcel record)",),
            ("parcel Location data (parcel id, taxing units, centroid, harvest load date) with owner Individuals (OWNS, LIVES_AT) and evidence Documents (HAS_RECORD, SHA-256)",),
            ("property ownership for an Indiana address in any of the 92 counties, beyond Beacon portal coverage", "dated tier-1 address evidence for the current-address verdict (harvest/assessment reported dates)"),
            ("the address is outside Indiana — IGIO/DLGF are Indiana-only and the run ends incomplete", "multiple exact-street parcels cannot be disambiguated by seed city/zip — candidates stay leads, never a guessed owner", "DLGF assessment search is erroring — the IGIO parcel still lands and the job ends incomplete naming the DLGF cause", SETTLED),
            (),
        ),
    "location_to_geocode": _g(
        "Add latitude/longitude to an address (US Census geocoder, Nominatim fallback) with precision provenance.",
        ("Location node with a street address",),
        ("the Location node enriched with latitude/longitude, geocode_source, geocode_precision, geocode_matched_address",),
        ("map display or imagery capture needs coordinates (Census geocoder, Nominatim fallback)", "distance/area analysis between subject addresses"),
        ("the address has no street component — street-less addresses end incomplete rather than pinning a city centroid", "coordinates already exist (skipped unless force is set)", "treating coordinates as parcel-exact — precision provenance (geocode_precision) bounds how exact the pin is", SETTLED),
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
        ("Bird's Eye coverage does not exist for the area — ends incomplete with sources noted", "expecting current imagery — Bird's Eye vintages can lag years behind overhead satellite", SETTLED),
        (HOST_API,),
    ),
        "location_to_historic_imagery": _g(
        "Capture archived satellite imagery vintages of an address (Esri Wayback).",
        ("Location node with a street address",),
        ("Image nodes (HAS_IMAGE) per vintage with capture dates",),
        ("how a property changed over time (Esri Wayback satellite vintages)", "corroborating occupancy/structures in a past period (e.g. a structure present in 2015, gone by 2020)"),
        ("expecting street-level detail — vintages are satellite overheads, not Street View", "expecting a vintage for every year — Wayback releases are irregular; gaps are reported, not filled", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
    "location_to_usps": _g(
        "Standardize an address USPS-style locally and, only with Mat-approved USPS API credentials configured, validate deliverability (standardized address, ZIP+4, DPV/delivery-point indicators).",
        ("Location node with a street address (house number or PO Box), city/state or ZIP",),
        ("the Location node enriched with usps_standardized_address, usps_deliverability_status, usps_zip_plus4 (+verified flag), usps_dpv_confirmation, usps_evidence_sha256, usps_collected_at",),
        ("normalizing address formatting for dedup/grouping before comparing sources", "checking whether an address is a real USPS delivery point (DPV Y/D/S/N, vacant, CMRA, business) when credentials are configured", "filling a verified ZIP+4 for mailing/identity matching when credentials are configured"),
        ("proving residency — USPS validation proves a delivery point exists, never that the subject lives there; it is excluded from address-verdict residency corroboration", "expecting ZIP+4/deliverability without credentials — USPS registration/license needs Mat approval, so unconfigured runs return local standardization only and close incomplete usps_registration_required", "non-US addresses (USPS validation is domestic-only) or street-less/vague addresses", SETTLED),
        ("optional USPS_CONSUMER_KEY + USPS_CONSUMER_SECRET vault keys (Mat-approved USPS developer registration; confirm Addresses API license/fees first) for live validation",),
    ),
    # --- Username / social ---
        "username_to_sherlock": _g(
        "Find accounts for a username across ~400 sites (Sherlock, host-side).",
        ("Username node with a handle value",),
        ("SocialAccount nodes with HAS_ACCOUNT edges",),
        ("a first username sweep across ~400 sites (Sherlock, host-side)", "discovering where a handle is registered before per-platform profile enrichment"),
        ("OPSEC: probes platform endpoints for the handle", "the handle is a common word/name — hits are candidates needing profile verification", "expecting profile data — Sherlock reports presence; Maigret extracts profiles", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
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
        ("a mid-depth username sweep (~600 sites) with a site list different from Sherlock/Maigret", "corroborating another sweep's hits with an independent site list"),
        ("OPSEC: probes platform endpoints for the handle", "the handle is a common word/name — hits are candidates needing per-platform profile verification", "a Sherlock/Maigret sweep already settled presence and no new sites are expected", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
        "username_to_whatsmyname": _g(
        "Find accounts for a username across ~690 sites (WhatsMyName dataset).",
        ("Username node with a handle value",),
        ("SocialAccount nodes with HAS_ACCOUNT edges",),
        ("corroborating another sweep with the independent WhatsMyName site list (~690 sites)", "a dataset-driven presence check when host-side sweeps are unavailable"),
        ("OPSEC: probes platform endpoints for the handle", "expecting profile extraction — presence signals only; Maigret extracts profile data", "the handle is a common word — hits mix many people", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
        "username_to_tookie": _g(
        "Find accounts for a username across ~400 sites (Tookie, host-side).",
        ("Username node with a handle value",),
        ("SocialAccount nodes with HAS_ACCOUNT edges",),
        ("another independent username sweep (~400 sites) for corroboration", "filling site-list gaps left by Sherlock/WhatsMyName"),
        ("OPSEC: probes platform endpoints for the handle", "the handle is generic — hits need per-platform verification", "two sweeps already agree and no gap remains — a third adds noise, not signal", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
        "username_to_deepfind": _g(
        "Run a categorized profile-presence sweep for a username (DeepFind).",
        ("Username node with a handle value",),
        ("SocialAccount nodes plus a categorized presence record (HAS_RECORD)",),
        ("presence results grouped by category (social, gaming, forums) for triage", "a categorized first look at where a handle exists before deeper sweeps"),
        ("OPSEC: probes platform endpoints for the handle", "expecting profile detail — DeepFind reports presence by category, not extracted profile data (Maigret extracts)", "the handle is generic — category hits mix namesakes", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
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
        ("a Sherlock sweep run locally in the container when the host-side username_to_sherlock path is unavailable", "username presence discovery without depending on the host API"),
        ("OPSEC: probes platform endpoints for the handle", "duplicating username_to_sherlock results — pick one Sherlock path per handle; the other is settled-noise", "the handle is generic — hits are candidates needing profile verification", SETTLED),
        (),
    ),
        "username_to_socials_maigret": _g(
        "Find social accounts for a username with Maigret run locally in the container (subprocess).",
        ("Username node with a handle value",),
        ("SocialAccount nodes with HAS_SOCIAL_ACCOUNT edges",),
        ("a Maigret sweep run locally in the container when the host-side username_to_maigret path is unavailable", "deep username discovery with profile extraction, host-independent"),
        ("OPSEC: probes platform endpoints for the handle", "duplicating username_to_maigret results — pick one Maigret path per handle", "a quick presence check suffices — Sherlock/WhatsMyName are lighter", SETTLED),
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
        ("Instagram profile detail (bio, counts, posts, profile photo) for a known handle", "a photo for the subject when the Instagram profile picture is public"),
        ("OPSEC: fetches the target's profile via real-Chrome public-profile access — platform-visible", "the account is private — only public data returns; followers/posts stay hidden", "the handle is unverified — confirm it is the subject's before treating profile facts as theirs", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
        "username_to_tiktok": _g(
        "Fetch a public TikTok profile (bio, counts, videos) for a handle.",
        ("Username node with a TikTok handle",),
        ("SocialAccount node with bio, counts, and video data",),
        ("TikTok profile detail (bio, counts, videos) for a known handle", "video/content context for a subject's known TikTok presence"),
        ("OPSEC: fetches the target's profile — platform-visible", "the account is private — only public data returns", "the handle is unverified — a same-named account is not evidence", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
        "username_to_x": _g(
        "Fetch a public X profile (bio, counts, recent posts) for a handle.",
        ("Username node with an X handle",),
        ("SocialAccount node with bio, counts, and recent posts",),
        ("X profile detail (bio, counts, recent posts) for a known handle", "recent-post context for a subject's known X presence"),
        ("OPSEC: fetches the target's profile — platform-visible", "the account is protected/suspended — only public data (or nothing) returns", "the handle is unverified — confirm identity before citing posts as the subject's", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
        "username_to_github_emails": _g(
        "Get published emails and profile data for a GitHub login (public GitHub API).",
        ("Username node with a GitHub login",),
        ("Email nodes (HAS_EMAIL) from profile/commit data plus the GitHub SocialAccount (HAS_PROFILE)",),
        ("attributing a GitHub handle to an email/person via public profile/commit data", "developer-identity pivots (handle → email → people-search/breach work)"),
        ("the user publishes no email and commits use noreply addresses — returns profile only", "treating a commit email as verified identity — commit metadata is self-asserted and spoofable", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable",),
    ),
})

GUIDANCE.update({
    # --- Website ---
        "website_to_domain": _g(
        "Extract the domain from a website URL by local parsing.",
        ("Website node with a URL",),
        ("Domain node with HAS_DOMAIN edge",),
        ("pivoting from a website to domain enrichment (WHOIS, subdomains, history)", "normalizing several website nodes under one domain before domain-level work"),
        ("the URL's domain is a mass platform (e.g. a social profile host) — domain enrichment would describe the platform, not the subject", "you need page-level facts — enrich the Website node directly instead of pivoting away", SETTLED),
        (),
    ),
        "website_to_text": _g(
        "Extract the visible text of a web page into a Phrase node for analysis and search.",
        ("Website node with a URL",),
        ("Phrase node with the page text (HAS_INNER_TEXT)",),
        ("reading page content into the graph for analysis, search, or LLM review", "capturing what a page says before it changes (pair with website_to_evidence for a hashed capture)"),
        ("OPSEC: fetches the target page — visible in target logs", "the page is JS-rendered and text extraction returns little — website_to_evidence captures rendered pages", "bulk site mapping is the goal — website_to_links/crawler map structure; this reads one page", SETTLED),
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
        ("harvesting contact emails/phones a site publishes on its pages (ReconCrawl)", "attributing a site to people via its published contacts"),
        ("OPSEC: crawls the target site — visible in target logs", "the site publishes no contacts — the crawl returns structure, not identifiers", "expecting full-site archival — this extracts contacts, not page evidence (website_to_evidence captures pages)", SETTLED),
        (),
    ),
        "tech_detect": _g(
        "Detect web technologies on a website via httpx/Wappalyzer fingerprinting.",
        ("Website node with a URL",),
        ("Technology nodes (name, version, category) with USES_TECHNOLOGY edges",),
        ("fingerprinting a site's stack (CMS, frameworks, analytics, versions) via httpx/Wappalyzer", "linking sites that share a distinctive stack or analytics fingerprint"),
        ("OPSEC: fetches and fingerprints the target site — visible in target logs", "expecting content — this identifies technologies, not page text (website_to_text/website_to_evidence cover content)", SETTLED),
        (),
    ),
        "website_to_webtrackers": _g(
        "Identify third-party trackers loaded by a web page.",
        ("Website node with a URL",),
        ("WebTracker nodes (company, purpose, data collected) with HAS_TRACKER edges",),
        ("attribution via shared tracker/analytics IDs across sites", "privacy/tracker analysis of a site (which companies receive its visitor data)"),
        ("OPSEC: loads the target page and observes its trackers — visible in target logs", "expecting content or links — this reports third-party trackers only", SETTLED),
        (),
    ),
        "website_to_subdomains": _g(
        "Find subdomains of a website's domain via the c99.nl scan API.",
        ("Website node with a URL/domain",),
        ("Website nodes for subdomain hosts (IS_SUBDOMAIN)",),
        ("subdomain discovery from a website seed via the c99.nl scan API", "a second subdomain source beside certificate-transparency data (domain_to_subdomains)"),
        ("domain_to_subdomains (keyless CT) already covered the domain and nothing new is expected", "expecting subdomains with no scan/CT footprint — dataset sources cannot see unlisted hosts", SETTLED),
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
        "List NFTs held by an Ethereum wallet via Etherscan (contracts, token IDs, collections, metadata).",
        ("CryptoWallet node with an ETH address",),
        ("CryptoNFT nodes (contract, token_id, collection, metadata/image URLs) with OWNS edges",),
        ("profiling a wallet's NFT holdings to find collection/community affiliations", "pivoting from a wallet to collections whose holder lists may name the subject", "checking whether a wallet holds a specific collection's token"),
        ("the wallet is not Ethereum/EVM — Etherscan NFT data covers ETH only", "expecting identity attribution — holdings show affiliation signals, not who controls the wallet", "the wallet's fungible-token/ETH transfers are the goal — use cryptowallet_to_transactions", SETTLED),
        ("ETHERSCAN_API_KEY vault key configured",),
    ),
    # --- CourtCase synthesis ---
        "courtcase_to_flm_docket": _g(
        "Summarize a court case's docket with the local LLM (host fetches MyCase case detail).",
        ("CourtCase node (from individual_to_mycase) with case_number/url",),
        ("Document docket summary (HAS_SUMMARY)",),
        ("a readable LLM summary of a case's docket events (host fetches MyCase case detail)", "triage of many cases to find the filings that matter"),
        ("the case has no MyCase detail to fetch", "treating the LLM summary as the record — verify filings/dates against the docket itself", "the case is not an Indiana MyCase case — detail fetch is MyCase-specific", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable", "local FLM service reachable"),
    ),
        "courtcase_to_flm_docs": _g(
        "Summarize a court case's documents with the local LLM (host fetches MyCase documents).",
        ("CourtCase node (from individual_to_mycase) with documents available",),
        ("Document summary of case documents (HAS_SUMMARY)",),
        ("extracting parties, addresses, and facts buried in case filings (host fetches MyCase documents)", "dissolution detail (children, property) from documents when the docket alone is thin"),
        ("the case has no accessible documents", "treating the LLM summary as the record — verify against the documents", "expecting sealed/restricted filings — only publicly accessible documents are summarized", SETTLED),
        ("host OSINT API (tps_project on the Kali box) reachable", "local FLM service reachable"),
    ),
    # --- External automation ---
        "n8n_connector": _g(
        "Send an entity to an investigator-configured n8n webhook workflow and ingest its response.",
        ("any node (Any input)", "webhook_url param pointing at an n8n workflow ending in Respond to Webhook"),
        ("nodes/data returned by the workflow response",),
        ("custom investigator-built automation that no built-in enricher covers (an n8n workflow ending in Respond to Webhook)", "bridging an external investigator-controlled process into the graph with structured ingest"),
        ("a built-in enricher already does the job — prefer the reviewed, guidance-covered tool", "the workflow's behavior/OPSEC is unreviewed — posture depends entirely on the workflow; review it before sending subject data", "no webhook_url is configured — the connector cannot run without an investigator-built workflow", SETTLED),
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
