"""OPSEC posture labels for registry enrichers.

Every enricher carries one of three posture labels so the
investigator can see, before launching, whether a tool can
leave a trace the subject (or a platform) could observe:

- ``passive`` — reads third-party or public datasets only
  (breach corpora, people-search aggregators, DNS/WHOIS/cert
  data, court and parcel records, imagery tiles, public chain
  data) or computes locally over data already in the graph.
  The target is never contacted and cannot observe the query.
- ``active`` — touches the target's own infrastructure,
  accounts, or profiles directly: crawling or fetching the
  target's website, TLS handshakes, port scans, fetching the
  target's social profiles, probing platforms for the target's
  username/email, or account-existence checks that can trigger
  site-side actions (registration/reset probes). The target or
  the platform can observe or log the interaction.
- ``standard`` — no target contact, but the query discloses
  subject data to a third party beyond a plain lookup (for
  example uploading a photo to a reverse-image search engine),
  or the mechanism is mixed. This is also the default for any
  enricher that has not been reviewed yet: unknown means
  "treat with care", never "assume passive".

The table below is curated per enricher (grouped by mechanism)
rather than derived from name heuristics, because the same
verb can hide either posture (``domain_to_ip`` resolves via
public DNS — passive; ``domain_to_tls`` handshakes with the
target host — active). A unit test asserts every registered
enricher appears in the table, so adding an enricher forces a
posture decision at review time.
"""
from typing import Dict, Tuple

POSTURE_PASSIVE = "passive"
POSTURE_STANDARD = "standard"
POSTURE_ACTIVE = "active"

# name -> (posture, one-line rationale)
POSTURES: Dict[str, Tuple[str, str]] = {
    # --- DNS / WHOIS / certificate / network datasets (passive) ---
    "asn_to_cidrs": (POSTURE_PASSIVE, "ASN-to-prefix dataset lookup (PDCP)."),
    "cidr_to_ips": (POSTURE_PASSIVE, "Prefix expansion from dataset (PDCP); no probing."),
    "domain_to_asn": (POSTURE_PASSIVE, "ASN dataset lookup for the domain's addresses."),
    "domain_to_dns": (POSTURE_PASSIVE, "DNS record dataset lookup (PDCP)."),
    "domain_to_history": (POSTURE_PASSIVE, "Historical WHOIS dataset (Whoxy)."),
    "domain_to_ip": (POSTURE_PASSIVE, "Public DNS resolution; target server not contacted."),
    "domain_to_root_domain": (POSTURE_PASSIVE, "Local string parsing only."),
    "domain_to_subdomains": (POSTURE_PASSIVE, "Certificate-transparency and passive-DNS datasets."),
    "domain_to_whois": (POSTURE_PASSIVE, "WHOIS registry lookup."),
    "domain_to_whois_history": (POSTURE_PASSIVE, "Historical WHOIS dataset (WhoisXML)."),
    "ip_to_asn": (POSTURE_PASSIVE, "ASN dataset lookup (PDCP)."),
    "ip_to_domain": (POSTURE_PASSIVE, "Reverse DNS (PTR) lookup."),
    "ip_to_fraudscore": (POSTURE_PASSIVE, "Third-party IP risk dataset (Scamlytics)."),
    "ip_to_infos": (POSTURE_PASSIVE, "Geo/ASN reference datasets."),
    "org_to_asn": (POSTURE_PASSIVE, "ASN dataset lookup (PDCP)."),
    "org_to_domains": (POSTURE_PASSIVE, "Reverse-WHOIS dataset (Whoxy)."),
    "org_to_infos": (POSTURE_PASSIVE, "Organization reference datasets."),
    "website_to_subdomains": (POSTURE_PASSIVE, "Subdomain dataset (C99); target not probed."),
    # --- Breach / leak / infostealer datasets (passive) ---
    "domain_to_dehashed": (POSTURE_PASSIVE, "Breach-corpus search (Dehashed)."),
    "email_to_breaches": (POSTURE_PASSIVE, "Breach-corpus search (HIBP)."),
    "email_to_device_hudsonrock": (POSTURE_PASSIVE, "Infostealer-log dataset (Hudson Rock)."),
    "email_to_hibp": (POSTURE_PASSIVE, "Breach-corpus search (HIBP)."),
    "email_to_intelligence": (POSTURE_PASSIVE, "Breach-corpus search (Dehashed)."),
    "email_to_xposedornot": (POSTURE_PASSIVE, "Breach-corpus search (XposedOrNot)."),
    "ip_to_intelligence": (POSTURE_PASSIVE, "Breach-corpus search (Dehashed)."),
    "phone_to_device_hudsonrock": (POSTURE_PASSIVE, "Infostealer-log dataset (Hudson Rock)."),
    "username_to_dehashed": (POSTURE_PASSIVE, "Breach-corpus search (Dehashed)."),
    "username_to_device_hudsonrock": (POSTURE_PASSIVE, "Infostealer-log dataset (Hudson Rock)."),
    # --- People-search aggregators and public records (passive) ---
    "email_to_tps": (POSTURE_PASSIVE, "People-search aggregator query (TruePeopleSearch)."),
    "individual_to_anywho": (POSTURE_PASSIVE, "People-search aggregator query (AnyWho)."),
    "individual_to_beacon": (POSTURE_PASSIVE, "County parcel-record portal query (Beacon)."),
    "individual_to_coresidence": (POSTURE_PASSIVE, "Derived from aggregator address data already collected."),
    "individual_to_domains": (POSTURE_PASSIVE, "Reverse-WHOIS dataset (Whoxy)."),
    "individual_to_fastpeoplesearch": (POSTURE_PASSIVE, "People-search aggregator query (FastPeopleSearch)."),
    "individual_to_findagrave": (POSTURE_PASSIVE, "Public memorial-record search (Find a Grave)."),
    "individual_to_ftn": (POSTURE_PASSIVE, "People-search aggregator query (FamilyTreeNow)."),
    "individual_to_idcrawl": (POSTURE_PASSIVE, "People-search aggregator query (IDCrawl)."),
    "individual_to_indiana_parcel": (POSTURE_PASSIVE, "Statewide parcel/assessor record search (DLGF + IGIO)."),
    "individual_to_imll": (POSTURE_PASSIVE, "Public marriage-license record search."),
    "individual_to_indiana_voter": (POSTURE_PASSIVE, "Official Indiana voter-registration exact-match lookup (seed-gated on full DOB + county)."),
    "individual_to_judyrecords": (POSTURE_PASSIVE, "Court-record aggregator query (Judy Records)."),
    "individual_to_legacy": (POSTURE_PASSIVE, "Obituary aggregator query (Legacy.com)."),
    "individual_to_mycase": (POSTURE_PASSIVE, "Public court-portal search (MyCase)."),
    "individual_to_nuwber": (POSTURE_PASSIVE, "People-search aggregator query (Nuwber)."),
    "individual_to_registries": (POSTURE_PASSIVE, "Retailer gift-registry search; registrant is not notified."),
    "individual_to_thatsthem": (POSTURE_PASSIVE, "People-search aggregator query (ThatsThem)."),
    "individual_to_tps": (POSTURE_PASSIVE, "People-search aggregator query (TruePeopleSearch)."),
    "location_to_beacon": (POSTURE_PASSIVE, "County parcel-record portal query (Beacon)."),
    "location_to_indiana_parcel": (POSTURE_PASSIVE, "Statewide parcel/assessor record search (IGIO + DLGF)."),
    "location_to_tps": (POSTURE_PASSIVE, "People-search aggregator query (TruePeopleSearch)."),
    "phone_to_cnam": (POSTURE_PASSIVE, "Caller-ID name dataset lookup (FreeCNAM)."),
    "phone_to_carrier": (POSTURE_PASSIVE, "Carrier dataset lookup (Veriphone)."),
    "phone_to_oldphonebook": (POSTURE_PASSIVE, "Digitized historical phone directories (Library of Congress)."),
    "phone_to_phoneinfoga": (POSTURE_PASSIVE, "Local number parsing plus carrier reference data."),
    "phone_to_prior_holder": (POSTURE_PASSIVE, "Aggregator number-history data."),
    "phone_to_tps": (POSTURE_PASSIVE, "People-search aggregator query (TruePeopleSearch)."),
    "phone_to_validator": (POSTURE_PASSIVE, "Numbering-plan validation data."),
    # --- Email/username reference lookups (passive) ---
    "email_to_domain": (POSTURE_PASSIVE, "Local parsing of the address."),
    "email_to_domains": (POSTURE_PASSIVE, "Reverse-WHOIS dataset (Whoxy)."),
    "email_to_emailrep": (POSTURE_PASSIVE, "Email-reputation dataset (EmailRep)."),
    "email_to_gravatar": (POSTURE_PASSIVE, "Hash lookup at Gravatar; the subject is not contacted."),
    "email_to_username": (POSTURE_PASSIVE, "Local parsing of the address."),
    "username_to_github_emails": (POSTURE_PASSIVE, "Public GitHub API data (commits/profiles)."),
    # --- Geocoding and imagery tiles (passive) ---
    "location_to_birdseye": (POSTURE_PASSIVE, "Aerial imagery tiles from a mapping service."),
    "location_to_geocode": (POSTURE_PASSIVE, "Geocoding service lookup."),
    "location_to_historic_imagery": (POSTURE_PASSIVE, "Archived satellite imagery tiles (Wayback vintages)."),
    "location_to_imagery": (POSTURE_PASSIVE, "Satellite/street imagery tiles from a mapping service."),
    "location_to_usps": (POSTURE_PASSIVE, "Local address standardization; with configured credentials, USPS deliverability dataset lookup (address disclosed to USPS only)."),
    # --- Public chain data (passive) ---
    "cryptowallet_to_nfts": (POSTURE_PASSIVE, "Public blockchain data (Etherscan)."),
    "cryptowallet_to_transactions": (POSTURE_PASSIVE, "Public blockchain data (Etherscan)."),
    # --- Local computation over graph/documents (passive) ---
    "courtcase_to_flm_docket": (POSTURE_PASSIVE, "Local LLM analysis of already-collected docket data."),
    "courtcase_to_flm_docs": (POSTURE_PASSIVE, "Local LLM analysis of already-collected documents."),
    "document_to_exif": (POSTURE_PASSIVE, "Local metadata extraction from a supplied document."),
    "document_to_obituary": (POSTURE_PASSIVE, "Parses a supplied obituary document."),
    "domain_to_dummy": (POSTURE_PASSIVE, "Test fixture; generates synthetic data locally."),
    "individual_to_dossier": (POSTURE_PASSIVE, "Synthesizes a dossier from graph data already collected."),
    "individual_to_email_permutations": (POSTURE_PASSIVE, "Local generation of likely address permutations."),
    "individual_to_family_graph": (POSTURE_PASSIVE, "Graph synthesis from relationships already collected."),
    "individual_to_flm_summary": (POSTURE_PASSIVE, "Local LLM summary of graph data already collected."),
    "individual_to_merge": (POSTURE_PASSIVE, "Graph merge operation; no external queries."),
    "individual_to_organization": (POSTURE_PASSIVE, "Derived from graph data already collected."),
    "individual_to_records": (POSTURE_PASSIVE, "Document synthesis from graph data already collected."),
    "individual_to_timeline": (POSTURE_PASSIVE, "Timeline synthesis from graph data already collected."),
    "ip_to_dummy_domains": (POSTURE_PASSIVE, "Test fixture; generates synthetic data locally."),
    "website_to_domain": (POSTURE_PASSIVE, "Local parsing of the URL."),
    "n8n_connector": (POSTURE_STANDARD, "Forwards the query to an investigator-configured n8n webhook; posture depends on that workflow."),
    # --- Third-party disclosure beyond a plain lookup (standard) ---
    "individual_to_dorks": (POSTURE_STANDARD, "Runs templated dork queries across DuckDuckGo/Bing/Google/Yandex from the investigator's real Chrome, disclosing subject identifiers to search engines; the target is not contacted directly."),
    "phone_to_variants": (POSTURE_STANDARD, "Searches quoted number-format variants from the investigator's real Chrome, disclosing the number to search engines; the target is not contacted directly."),
    "document_to_reverse_image": (POSTURE_STANDARD, "Uploads the image to a reverse-image search engine (Yandex); target not contacted, image disclosed."),
    "email_to_behindtheemail": (POSTURE_STANDARD, "Third-party address-intelligence service; may probe mail infrastructure."),
    "image_to_yandex": (POSTURE_STANDARD, "Uploads the image to Yandex reverse-image search; target not contacted, image disclosed."),
    "individual_to_reverse_image": (POSTURE_STANDARD, "Uploads subject photos to a reverse-image search engine; target not contacted, images disclosed."),
    # --- Direct target contact (active) ---
    "domain_to_tls": (POSTURE_ACTIVE, "TLS handshake with the target host; visible in target logs."),
    "domain_to_website": (POSTURE_ACTIVE, "Fetches the target website to read its metadata."),
    "phone_to_infos": (POSTURE_ACTIVE, "Probes Amazon/Snapchat/Instagram registration for the number (Ignorant modules, hardcoded +33 country code); platforms observe the checks."),
    "email_to_blackbird": (POSTURE_ACTIVE, "Probes platforms for accounts tied to the target email."),
    "email_to_holehe": (POSTURE_ACTIVE, "Registration/reset endpoint checks; can trigger site-side actions and mail."),
    "email_to_socialscan": (POSTURE_ACTIVE, "Probes platforms for accounts tied to the target email."),
    "email_to_zehef": (POSTURE_ACTIVE, "Account-existence checks against sites for the target email."),
    "individual_to_photos": (POSTURE_ACTIVE, "Fetches the subject's photos from their linked social profiles."),
    "ip_to_ports": (POSTURE_ACTIVE, "Port scanning of the target IP (executed by PDCP, still target-visible)."),
    "tech_detect": (POSTURE_ACTIVE, "Fetches and fingerprints the target website."),
    "username_to_blackbird": (POSTURE_ACTIVE, "Probes platform endpoints for the target username."),
    "username_to_bluesky": (POSTURE_ACTIVE, "Fetches the target's Bluesky profile."),
    "username_to_deepfind": (POSTURE_ACTIVE, "Probes platform endpoints for the target username."),
    "username_to_instagram": (POSTURE_ACTIVE, "Fetches the target's Instagram profile."),
    "username_to_maigret": (POSTURE_ACTIVE, "Probes platform endpoints for the target username."),
    "username_to_sherlock": (POSTURE_ACTIVE, "Probes platform endpoints for the target username."),
    "username_to_socials_maigret": (POSTURE_ACTIVE, "Probes platform endpoints for the target username."),
    "username_to_socials_sherlock": (POSTURE_ACTIVE, "Probes platform endpoints for the target username."),
    "username_to_socialscan": (POSTURE_ACTIVE, "Probes platform endpoints for the target username."),
    "username_to_tiktok": (POSTURE_ACTIVE, "Fetches the target's TikTok profile."),
    "username_to_tookie": (POSTURE_ACTIVE, "Probes platform endpoints for the target username."),
    "username_to_whatsmyname": (POSTURE_ACTIVE, "Probes platform endpoints for the target username."),
    "username_to_x": (POSTURE_ACTIVE, "Fetches the target's X profile."),
    "website_to_crawler": (POSTURE_ACTIVE, "Crawls the target website."),
    "website_to_evidence": (POSTURE_ACTIVE, "Visits and captures the target page; visible in target logs."),
    "website_to_links": (POSTURE_ACTIVE, "Fetches target pages to extract links."),
    "website_to_text": (POSTURE_ACTIVE, "Fetches the target page's text."),
    "website_to_webtrackers": (POSTURE_ACTIVE, "Loads the target page and observes its trackers."),
}


def posture_for(enricher_name: str) -> Dict[str, str]:
    """Return the OPSEC posture label for one enricher.

    Args:
        enricher_name: Registry name of the enricher.

    Returns:
        Dict with ``posture`` (passive/standard/active),
        ``rationale`` (one-line mechanism explanation), and
        ``reviewed`` ("true"/"false" — false when the enricher
        is missing from the curated table and the cautious
        ``standard`` default was applied).
    """
    entry = POSTURES.get(enricher_name)
    if entry is None:
        return {
            "posture": POSTURE_STANDARD,
            "rationale": "Not yet reviewed; treat as standard until classified.",
            "reviewed": "false",
        }
    posture, rationale = entry
    return {"posture": posture, "rationale": rationale, "reviewed": "true"}


def unreviewed_enrichers(registered_names) -> list:
    """List registered enrichers missing from the posture table.

    Args:
        registered_names: Iterable of registry enricher names.

    Returns:
        Sorted names with no curated posture entry.
    """
    return sorted(name for name in registered_names if name not in POSTURES)
