"""Per-enricher unit tests: authorization gate, host outcomes, provenance.

Runs every custom enricher through the stub harness with the host API
and FLM mocked at the transport boundary. For each enricher:

- an authorized input produces output nodes carrying provenance
  (collected_at + source) and the expected relationships;
- an unauthorized Individual (related person / missing role) is
  dropped in preprocess and never reaches the host API;
- a host error (HTTP 500 / error payload) yields no output and no
  crash;
- discovered relatives and spouses are marked family_member with
  enrichment_allowed True (relatives unrestricted — Mat, 2026-12-01);
  associates, residents, co-owners, and reverse-lookup discoveries
  stay restricted: enrichment_allowed is False.

Run: python3 -m unittest tests.test_enrichers -v   (or directly)
"""
from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent))

import enricher_harness as harness  # noqa: E402

HANDLES = harness.install_stubs()
T = HANDLES["types"]

TPS_PERSON: Dict[str, Any] = {
    "name": "Jane Q Public",
    "born": "March 1985",
    "age": 41,
    "phones": [{"number": "8125550100"}],
    "emails": ["jane@example.com"],
    "current_address": {
        "street": "1 Main St", "city": "Terre Haute",
        "state": "IN", "zip": "47805",
    },
    "previous_addresses": [
        {"street": "9 Old Rd", "city": "Terre Haute",
         "state": "IN", "zip": "47802"}
    ],
    "possible_relatives": [{"name": "John Public", "age": 45}],
    "possible_associates": [{"name": "Sam Side", "age": 30}],
}

PARCEL: Dict[str, Any] = {
    "parcel_id": "84-06-02-154-003.000-002",
    "address": {"street": "1911 Spang Ave", "city": "Terre Haute", "zip": "47804"},
    "owner": {"name": "PUBLIC JANE Q & DOE JOHN"},
    "legal_description": "LOT 1",
    "legal_acres": "0.25",
    "class": "510",
    "taxing_district": "Terre Haute",
    "dwelling": {"year_built": "1950", "bed_rooms": "3",
                 "full_baths": "1", "finished_area": "1200"},
    "valuation": {"total": {"2025": "90000"}},
    "report_url": "https://beacon.example/parcel",
    "media": {"photos": [], "sketch": ""},
    "media_files": {"photos": [], "sketch": ""},
}

# Person-verification block the host API returns for a confirmed
# match (name agreement + corroboration). People-search fixtures
# below carry it: enrichers must refuse to fan out without it.
VERIFIED = {
    "verified": True,
    "ambiguous": False,
    "chosen_verdict": {
        "verified": True, "score": 0.92, "name_agreement": "exact",
        "corroborators": ["age", "city_state"], "rejects": [],
        "reasons": ["name matches exactly", "age within 2 years"],
    },
    "candidate_verdicts": [],
}

HOST_RESPONSES: Dict[str, Dict[str, Any]] = {
    "/trigger-tps": {
        "match_found": True, "match_status": "selected",
        "person": TPS_PERSON, "verification": VERIFIED,
    },
    "/trigger-tps-phone": {
        "match_found": True, "person": TPS_PERSON,
        "candidates": [
            {"name": "Jane Q Public", "age": 41, "current_city": "Terre Haute",
             "current_state": "IN", "prior_locations": [],
             "relatives_preview": ["John Public"], "detail_url": "https://tps.example/jane"},
            {"name": "Bob Prior", "age": 50, "current_city": "Indianapolis",
             "current_state": "IN", "prior_locations": ["Terre Haute, IN"],
             "relatives_preview": [], "detail_url": "https://tps.example/bob"},
            {"name": "Carol Elsewhere", "age": 33, "current_city": "Miami",
             "current_state": "FL", "prior_locations": ["Tampa, FL"],
             "relatives_preview": [], "detail_url": "https://tps.example/carol"},
        ],
    },
    "/trigger-tps-email": {"match_found": True, "person": TPS_PERSON},
    "/trigger-tps-address": {
        "residents": [
            {"name": "Jane Q Public", "age": 41},
            {"name": "John Public", "age": 45},
        ]
    },
    "/trigger-ftn": {
        "status": "success",
        "verification": VERIFIED,
        "person": {
            "name": "Jane Q Public", "age": 41,
            "current_address": {
                "street": "1 Main St", "city": "Terre Haute",
                "state": "IN", "zip": "47805",
            },
            "phones": [{"number": "8125550100"}],
            "relatives": [{"name": "John Public", "age": 45}],
        },
    },
    "/trigger-imll": {
        "records": [
            {
                "license_number": "ML-2014-001",
                "marriage_date": "2014-11-01",
                "issuing_county": "Vigo",
                "applicant_1": "PUBLIC, JANE Q",
                "applicant_2": "DOE, JOHN",
                "spouse": "John Doe",
                "officiant": "REV SMITH",
            }
        ]
    },
    "/trigger-mycase": {
        "processed": [
            {
                "case_number": "84D01-2001-CC-000001",
                "status": "Open",
                "court": "Vigo Superior Court 1",
                "filing_date": "2020-01-15",
                "case_type": "Civil Collection",
                "parties": ["Jane Q Public", "Acme Bank"],
                "charges": [],
                "detail_url": "https://mycase.example/case/1",
            }
        ]
    },
    "/trigger-beacon-name": {"status": "success", "parcel": PARCEL},
    "/trigger-beacon-address": {"status": "success", "parcel": PARCEL},
    "/trigger-merge": {
        "merges": [
            {
                "duplicate_id": "4:node:2", "canonical_id": "4:node:1",
                "verdict": "strong", "confidence": 0.95,
                "merged_props": {
                    "full_name": "Jane Q Public", "first_name": "Jane",
                    "middle_name": "Q", "last_name": "Public",
                    "birth_date": "1985-03", "age": 41, "aliases": [],
                },
            }
        ],
        "flagged": [], "partial_failures": [], "reviewed": 2,
    },
    "/trigger-blackbird": {
        "found": [{"url": "https://example.com/jane", "site": "Example"}]
    },
    "/trigger-holehe": {"registered": [{"site": "example.com"}]},
    "/trigger-phoneinfoga": {"country": "US", "e164": "+18125550100"},
    "/trigger-sherlock": {
        "found": [{"url": "https://example.com/jane", "site": "Example"}]
    },
    "/trigger-maigret": {
        "found": [{"url": "https://example.com/jane", "site": "Example"}]
    },
    "/trigger-tookie": {
        "found": [{"url": "https://example.com/jane", "site": "Example"}]
    },
    "/trigger-mycase-case": {
        "docket_text": "01/15/2020 Complaint filed. 02/01/2020 Summons issued."
    },
    "/trigger-mycase-docs": {
        "documents": [
            {
                "name": "Complaint.pdf", "status": "ok",
                "extracted_text": "Plaintiff alleges nonpayment of a loan.",
            }
        ]
    },
    "/trigger-findagrave": {
        "candidates": [{"name": "Jane Q Public", "score": 0.9}],
        "chosen": {
            "name": "Jane Q Public", "score": 0.9,
            "birth_date": "1985-03-04", "birth_place": "Terre Haute, IN",
            "death_date": "2020-05-06", "death_place": "Terre Haute, IN",
            "cemetery": {"name": "Highland Lawn Cemetery", "cemetery_id": "123"},
            "bio_text": "Jane Q Public passed away. She is survived by her son Tim Public and daughter Ann Smith.",
            "photos": ["https://images.findagrave.com/photos/jane.jpg"],
            "url": "https://www.findagrave.com/memorial/999/jane-public",
            "family": {
                "spouse": [{"name": "John Public", "birth_year": 1983, "death_year": 2019}],
                "children": [{"name": "Tim Public", "birth_year": 2010}],
            },
        },
        "obituary": {
            "deceased": {"name": "Jane Q Public"},
            "survivors": [
                {"name": "Tim Public", "relationship_to_deceased": "son", "basis": "stated",
                 "cited_text": "survived by her son Tim Public"},
                {"name": "Ann Smith", "relationship_to_deceased": "daughter", "basis": "stated",
                 "maiden_name": "Public", "cited_text": "daughter Ann Smith"},
            ],
            "predeceased": [],
            "poi_relationships": [],
        },
    },
    "/trigger-obituary-parse": {
        "parsed": {
            "deceased": {"name": "James Doe"},
            "survivors": [
                {"name": "Jon Doe", "relationship_to_deceased": "son", "basis": "stated",
                 "cited_text": "survived by his son Jon Doe"},
                {"name": "Jane Smith", "relationship_to_deceased": "daughter", "basis": "stated",
                 "maiden_name": "Doe", "cited_text": "daughter Jane Smith"},
            ],
            "predeceased": [],
        },
        "poi_relationships": [],
    },
    "/trigger-phone-validate": {
        "normalized": {
            "e164": "+18125550100", "valid": True, "line_type": "mobile",
            "region": "Indiana", "country_code": 1,
            "timezones": ["America/New_York"], "carrier": None,
        },
        "thisnumber": {
            "country": "United States", "location": "Indiana",
            "rate_center": "TERRE HAUTE", "carrier": "EXAMPLE WIRELESS",
            "complaints": 0, "url": "https://www.thisnumber.com/812-555-0100",
        },
    },
    "/trigger-phone-variants": {
        "normalized": {"e164": "+18125550100"},
        "variants_searched": ["812-555-0100", "(812) 555-0100"],
        "results": [
            {"url": "https://example.com/listing", "title": "Listing",
             "snippet": "Call 812-555-0100", "variant": "812-555-0100"},
        ],
    },
    "/trigger-behindtheemail": {
        "display_name": "Jane Q Public", "email": "jane@example.com",
        "accounts_found": 3, "active_since": "Jan 2020",
        "latest_activity": "Nov 2026",
        "names": ["Jane Q Public"], "locations": ["Terre Haute, Indiana, United States"],
        "dates": [{"date": "Feb 8, 2023", "kind": "Joined"}],
        "services": [
            {"service": "GitHub", "category": "Developer",
             "url": "https://github.com",
             "fields": {"joined": "Feb 8, 2023", "public_repos": "2"},
             "details": ["Jane Q Public"]},
        ],
        "has_accounts": [{"service": "Spotify", "url": "https://open.spotify.com"}],
        "masked": {"usernames": 1, "phone_numbers": 1, "links": 2},
        "photo_count": 2,
    },
    "/trigger-zehef": {
        "email": "jane@example.com",
        "gravatar": {
            "profile_url": "https://gravatar.com/janeq",
            "display_name": "Jane Q Public", "preferred_username": "janeq",
            "photos": ["https://2.gravatar.com/avatar/abc"],
            "accounts": [{"domain": "github.com", "url": "https://github.com/janeq",
                          "username": "janeq", "verified": True}],
            "location": "Terre Haute, IN",
        },
        "github": [{"login": "janeq", "url": "https://github.com/janeq",
                    "avatar_url": "https://avatars.example/janeq.png",
                    "name": "Jane Q Public"}],
        "breaches": {"breach_names": ["ExampleBreach"], "details": [], "count": 1},
        "pastes": [], "errors": {},
    },
    "/trigger-whatsmyname": {
        "username": "janeq", "checked": 690, "dataset_sites": 690,
        "found": [
            {"site": "GitLab", "url": "https://gitlab.com/janeq",
             "category": "coding", "status_code": 200},
        ],
    },
    "/trigger-thatsthem": {
        "verification": VERIFIED,
        "candidates": [{"name": "Jane Q Public", "score": 0.95}],
        "chosen": {
            "name": "Jane Q Public", "score": 0.95,
            "aliases": ["Jane Public"], "city": "Terre Haute", "state": "IN",
            "birth_month": 3, "birth_year": 1985, "age": 41,
            "phone_prefixes": ["812-555-"],
            "partial_phones": [{
                "raw": "812-555-", "pattern": "812555????", "area": "812",
                "exchange": "555", "last4": "", "visible_digits": 6,
                "complete": False,
            }],
            "partial_emails": [{
                "raw": "j@example.com", "local_prefix": "j",
                "local_suffix": "", "domain": "example.com",
                "visible_local": 1, "complete": False,
            }],
            "partial_corroboration": {"tier": "none", "evidence": [], "conflicts": []},
            "current_address": {"street": "Main St", "city": "Terre Haute",
                                "state": "IN", "zip": "47805", "partial": True},
            "previous_addresses": [
                {"street": "Old Rd", "city": "Terre Haute", "state": "IN",
                 "zip": "47802", "partial": True},
            ],
            "masked_emails": ["j@example.com"],
            "family": ["John Public"],
            "associates": ["Sam Side"],
        },
        "search_url": "https://thatsthem.com/name/Jane-Public",
    },
    "/trigger-photo-collect": {
        "photos": [
            {"url": "https://images.findagrave.com/photos/jane.jpg",
             "source": "findagrave", "phash": "abcd1234abcd1234",
             "width": 800, "height": 600, "bytes": 50000,
             "file": "/tmp/photos/jane-q-public/abcd1234abcd1234.jpg",
             "exif": {}},
        ],
        "duplicates": [], "failures": [],
    },
    "/trigger-anywho": {
        "verification": VERIFIED,
        "candidates": [{"name": "Jane Q Public", "score": 1.0}],
        "chosen": {
            "name": "Jane Q Public", "score": 1.0, "age": 41,
            "aliases": ["Jane Public"],
            "detail_url": "https://www.anywho.com/people/jane+public/indiana/terre+haute/a123",
            "counts": {"phone numbers": 2, "relatives": 1},
            "detail": {
                "name": "Jane Q Public", "age": 41, "aliases": ["Jane Public"],
                "phones": [{"prefix": "(812) 555-", "city_state": "Terre Haute, IN", "carrier": "EXAMPLE"}],
                "partial_phones": [{
                    "raw": "(812) 555-", "pattern": "812555????", "area": "812",
                    "exchange": "555", "last4": "", "visible_digits": 6,
                    "complete": False, "carrier": "EXAMPLE",
                    "city_state": "Terre Haute, IN",
                }],
                "masked_emails": [{"masked": "j@example.com", "provider": "Example", "profiles": 2}],
                "partial_emails": [{
                    "raw": "j@example.com", "local_prefix": "j",
                    "local_suffix": "", "domain": "example.com",
                    "visible_local": 1, "complete": False,
                    "provider": "Example", "profiles": 2,
                }],
                "addresses": [
                    {"street": "Main St", "city": "Terre Haute", "state": "IN", "zip": "",
                     "partial": True, "valid_from": "2019", "valid_until": "2026",
                     "residence_type": "single family home"},
                ],
                "relatives": [{"name": "John Public", "age": 45}],
                "online_presence": "Jane Q Public has an online presence.",
                "legal_records": 1,
            },
        },
        "search_url": "https://www.anywho.com/people/jane+public/indiana",
    },
    "/trigger-idcrawl": {
        "verification": VERIFIED,
        "people_found": 12,
        "background_records": [{"name": "Jane Q Public", "age": 41, "score": 0.95}],
        "chosen": {
            "name": "Jane Q Public", "age": 41, "city": "Terre Haute",
            "state": "IN", "lived_in": ["Sullivan, IN"],
            "relatives": ["John Public"], "score": 0.95,
        },
        "public_records": [
            {"name": "Jane Public", "masked_email": "J*****@example.com",
             "phone_prefix": "(812) 555-", "street": "Main St",
             "city": "Terre Haute", "state": "IN"},
        ],
        "social_profiles": [
            {"platform": "Instagram", "handle": "janeq", "display_name": "Jane Q",
             "url": "https://www.instagram.com/janeq/", "context": "Jane Q - @janeq"},
        ],
        "linkedin_profiles": [
            {"platform": "LinkedIn", "handle": "jane-public",
             "url": "https://www.linkedin.com/in/jane-public", "context": "Jane Public Owner"},
        ],
        "usernames": ["janeq", "jane.public"],
        "image_sources": ["example.com"],
        "search_url": "https://www.idcrawl.com/jane-public",
    },
    "/trigger-nuwber": {
        "verification": VERIFIED,
        "candidates": [{"name": "Jane Q Public", "score": 0.95}],
        "chosen": {
            "name": "Jane Q Public", "score": 0.95, "age": 41,
            "detail_url": "https://nuwber.com/person/0123456789abcdef01234567",
            "detail": {
                "name": "Jane Q Public", "age": 41, "dob": "1985-03-04",
                "phones": ["812-555-0100"],
                "current_address": {"street": "1911 Spang Ave", "city": "Terre Haute",
                                    "state": "IN", "zip": "47804", "partial": False},
                "address_history": [
                    {"street": "9 Old Rd", "city": "Terre Haute", "state": "IN",
                     "zip": "47802", "partial": False,
                     "valid_from": "2010", "valid_until": "2019"},
                ],
                "property": [{"label": "home value", "value": "$120,000"}],
                "relatives": [
                    {"name": "John Public", "relationship": "spouse",
                     "basis": "stated", "cited_text": "Who is Jane's spouse? John Public."},
                ],
                "faq": [{"question": "Who is Jane Q Public's spouse?",
                         "answer": "Jane Q Public's spouse is John Public."}],
            },
        },
        "search_url": "https://nuwber.com/name/jane-public/in",
    },
    "/trigger-deepfind": {
        "username": "janeq",
        "found": [
            {"platform": "GitHub", "category": "Professional", "url": "https://github.com/janeq"},
            {"platform": "Instagram", "category": "Social", "url": "https://instagram.com/janeq"},
        ],
    },
    "/trigger-social-profile": {
        "found": True, "handle": "janeq", "display_name": "Jane Q Public",
        "bio": "IT consultant in Terre Haute", "bio_link": "https://example.com",
        "verified": False, "followers": 1200, "following": 300,
        "likes": 5400, "video_count": 12, "post_count": 34,
        "avatar_url": "https://cdn.example/janeq.jpg",
        "url": "https://www.tiktok.com/@janeq",
        "joined": "March 2020", "born": "March 4, 1985",
        "videos": [{"url": "https://www.tiktok.com/@janeq/video/1", "thumbnail": None, "alt": "demo"}],
        "posts": [{"text": "Hello from Terre Haute", "url": "https://x.com/janeq/status/1", "datetime": "2026-11-30T12:00:00Z"}],
    },
    "/trigger-bluesky": {
        "found": True, "handle": "janeq.bsky.social", "did": "did:plc:abc123",
        "display_name": "Jane Q Public", "bio": "IT consultant",
        "avatar_url": "https://cdn.example/janeq.jpg", "banner_url": None,
        "followers": 88, "following": 42, "post_count": 17,
        "created_at": "2024-02-01T00:00:00Z",
        "url": "https://bsky.app/profile/janeq.bsky.social",
        "posts": [{"text": "First post", "created_at": "2024-02-02T00:00:00Z",
                   "url": "https://bsky.app/profile/janeq.bsky.social/post/1",
                   "likes": 3, "reposts": 1, "replies": 0}],
        "candidates": [],
    },
    "/trigger-legacy": {
        "candidates": [{"name": "James Doe", "score": 0.9}],
        "chosen": {
            "name": "James Doe", "score": 0.9,
            "death_date": "2020-05-06", "location": "Terre Haute, IN",
            "snippet": "James Doe passed away. He is survived by his son Jon Doe.",
            "url": "https://www.legacy.com/person/james-doe-12345",
            "detail": {
                "name": "James Doe", "death_date": "2020-05-06",
                "location": "Terre Haute, IN",
                "obituary_text": "James Doe, 80, passed away. He is survived by his son Jon Doe and daughter Jane Smith of Terre Haute.",
                "truncated": False, "funeral_home": "Example Funeral Home",
            },
        },
        "obituary": {
            "deceased": {"name": "James Doe", "death_date": "2020-05-06"},
            "survivors": [
                {"name": "Jon Doe", "relationship_to_deceased": "son", "basis": "stated",
                 "cited_text": "survived by his son Jon Doe"},
                {"name": "Jane Smith", "relationship_to_deceased": "daughter", "basis": "stated",
                 "maiden_name": "Doe", "city": "Terre Haute", "state": "IN",
                 "cited_text": "daughter Jane Smith of Terre Haute"},
            ],
            "predeceased": [],
        },
        "poi_relationships": [],
        "search_url": "https://www.legacy.com/obituaries/search?query=James+Doe",
    },
    "/trigger-github-emails": {
        "username": "janeq",
        "profile": {"login": "janeq", "name": "Jane Q Public",
                    "url": "https://github.com/janeq",
                    "avatar_url": "https://avatars.example/janeq.png",
                    "blog": "https://example.com", "company": "Wabash Valley IT",
                    "location": "Terre Haute, IN", "bio": "IT",
                    "public_repos": 4, "followers": 9,
                    "created_at": "2023-02-08T00:00:00Z"},
        "emails": [{"email": "jane@example.com", "name": "Jane Q",
                    "source": "commit author in janeq/demo", "repo": "janeq/demo",
                    "noreply": False}],
        "noreply_emails": [{"email": "123+janeq@users.noreply.github.com",
                            "name": "Jane Q", "source": "commit author in janeq/demo",
                            "repo": "janeq/demo", "noreply": True}],
        "errors": {},
    },
    "/trigger-email-permutations": {
        "generated": 105, "checked": 105,
        "validated": [{"email": "jane.public@example.com",
                       "signals": ["gravatar_profile"], "breach_count": None}],
        "unvalidated": ["jpublic@example.com"],
    },
    "/trigger-xposedornot": {
        "email": "jane@example.com", "count": 2,
        "breach_names": ["ExampleBreach", "OtherBreach"],
        "details": [{"breach": "ExampleBreach", "xposed_records": 1000,
                     "xposed_date": "2020-01-01", "domain": "example.com"}],
    },
    "/trigger-hibp": {
        "email": "jane@example.com", "count": 1,
        "breaches": [{"name": "ExampleBreach", "title": "Example",
                      "domain": "example.com", "breach_date": "2020-01-01",
                      "pwn_count": 1000, "data_classes": ["Email addresses"],
                      "is_verified": True, "is_sensitive": False}],
        "pastes": [{"source": "Pastebin", "id": "abc", "title": None,
                    "date": "2021-01-01", "email_count": 5}],
    },
    "/trigger-socialscan": {
        "username": "janeq", "email": "jane@example.com",
        "taken": ["GitHub"], "available": ["GitLab"], "unknown": ["Reddit"],
        "platforms": {
            "GitHub": {"status": "taken", "url": "https://github.com/janeq", "http": 200},
            "GitLab": {"status": "available", "url": "https://gitlab.com/janeq", "http": 404},
            "Reddit": {"status": "unknown", "url": "https://www.reddit.com/user/janeq/", "http": 200},
        },
        "registered": ["Gravatar", "GitHub"],
        "details": {
            "gravatar": {"display_name": "Jane Q Public", "username": "janeq",
                         "profile_url": "https://gravatar.com/janeq"},
            "github": [{"login": "janeq", "url": "https://github.com/janeq"}],
        },
    },
    "/trigger-dorks": {
        "results": [
            {"url": "https://example.com/jane", "title": "Jane Q Public",
             "snippet": "Listing", "engine": "duckduckgo",
             "query": '"Jane Q Public"', "target_kind": "name", "target": "Jane Q Public"},
            {"url": "https://example.org/profile", "title": "Profile",
             "snippet": "Email jane@example.com", "engine": "bing",
             "query": '"jane@example.com"', "target_kind": "email", "target": "jane@example.com"},
        ],
        "errors": {"google": "google consent wall"},
        "queries_run": 12,
    },
    "/trigger-records-directory": {
        "markdown": "# Public records routes — Jane Q Public (IN)\n\n## Court\n- **Indiana MyCase (Odyssey)** — https://public.courts.in.gov/mycase/",
        "entries": [{"jurisdiction": "IN", "record_type": "court",
                     "source": "Indiana MyCase (Odyssey)",
                     "url": "https://public.courts.in.gov/mycase/",
                     "access": "Free", "cost": "Free"}],
        "jurisdiction": "IN", "record_types": ["court"],
    },
    "/trigger-reverse-image": {
        "image_url": "https://images.findagrave.com/photos/jane.jpg",
        "launchers": {
            "google_lens": "https://lens.google.com/uploadbyurl?url=x",
            "yandex": "https://yandex.com/images/search?url=x",
            "tineye": "https://tineye.com/search?url=x",
        },
        "engines": {
            "tineye": {"matches": 2, "error": None, "results": [
                {"url": "https://example.com/photo", "title": "Match"}]},
            "google_lens": {"matches": 1, "error": None, "results": [
                {"url": "https://example.org/jane", "title": "Jane"}]},
            "yandex": {"matches": None, "error": "captcha wall", "results": []},
        },
    },
    "/trigger-exif": {
        "source": "https://images.findagrave.com/photos/jane.jpg",
        "engine": "exiftool", "make": "Canon", "model": "EOS R5",
        "serial": "123456789", "lens": "RF24-70",
        "datetime_original": "2024:06:01 12:00:00",
        "gps": {"latitude": 39.4667, "longitude": -87.4139},
        "author": "Jane Q", "software": "Lightroom",
        "width": 4000, "height": 3000,
        "thumbnail": {"file": "/tmp/thumb_abc.jpg", "bytes": 12000,
                      "phash": "abcd1234abcd1234"},
        "serial_queries": ['"123456789"'],
        "raw": {"EXIF:Make": "Canon"},
    },
}


class _FakeResponse:
    def __init__(self, status_code: int, payload: Dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = str(payload)

    def json(self) -> Dict[str, Any]:
        return self._payload


class HostMock:
    """Transport-level mock for host_api_client.post + requests.post."""

    def __init__(self) -> None:
        self.calls: List[str] = []
        self.payloads: Dict[str, Any] = {}
        self.mode = "ok"  # ok | http500 | error_payload

    def post(self, url: str, json: Any = None, timeout: int = 300) -> _FakeResponse:
        path = "/" + url.rstrip("/").split("/")[-1]
        # host_api_post builds {base}{path}; path may contain dashes only
        for known in HOST_RESPONSES:
            if url.endswith(known):
                path = known
                break
        self.calls.append(path)
        self.payloads[path] = json or {}
        if self.mode == "http500":
            return _FakeResponse(500, {"error": "host exploded"})
        if self.mode == "error_payload":
            return _FakeResponse(200, {"error": "lookup failed", "status": "error"})
        return _FakeResponse(200, HOST_RESPONSES.get(path, {}))

    def flm_post(self, url: str, json: Any = None, timeout: int = 300, **_kw: Any) -> _FakeResponse:
        self.calls.append("FLM")
        if self.mode != "ok":
            return _FakeResponse(500, {"error": "flm down"})
        return _FakeResponse(
            200,
            {"choices": [{"message": {"content": "Summary: subject overview."}}]},
        )


def authorized_individual() -> Any:
    return T["Individual"](
        full_name="Jane Q Public", first_name="Jane", middle_name="Q",
        last_name="Public", investigation_role="primary_subject",
        enrichment_allowed=True,
    )


def restricted_individual() -> Any:
    return T["Individual"](
        full_name="John Public", first_name="John", last_name="Public",
        investigation_role="related_person", enrichment_allowed=False,
    )


def run_enricher(path: str, inputs: List[Any], mock: HostMock) -> Any:
    """Load an enricher, wire mocks, execute, return the instance."""
    cls = harness.load_enricher(path)
    HANDLES["host_api_client"].post = mock.post
    import requests

    original = requests.post
    requests.post = mock.flm_post  # type: ignore[assignment]
    try:
        enricher = cls()
        results = asyncio.run(enricher.execute(list(inputs)))
        enricher._results = results
        return enricher
    finally:
        requests.post = original  # type: ignore[assignment]


def assert_provenance(test: unittest.TestCase, enricher: Any) -> None:
    for node in enricher.created_nodes:
        test.assertTrue(
            getattr(node, "collected_at", None),
            f"node missing collected_at: {node!r}",
        )


def assert_restricted(test: unittest.TestCase, node: Any) -> None:
    test.assertFalse(
        getattr(node, "enrichment_allowed", None),
        f"discovered person not restricted: {node!r}",
    )


def assert_family(test: unittest.TestCase, node: Any) -> None:
    test.assertEqual(
        getattr(node, "investigation_role", None), "family_member",
        f"relative not marked family_member: {node!r}",
    )
    test.assertTrue(
        getattr(node, "enrichment_allowed", None),
        f"relative not unrestricted: {node!r}",
    )


class IndividualEnricherTests(unittest.TestCase):
    def test_tps_enriches_subject_family_unrestricted_associates_restricted(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_tps.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-tps", mock.calls)
        self.assertTrue(enr.created_nodes)
        assert_provenance(self, enr)
        individuals = [
            n for n in enr.created_nodes if type(n).__name__ == "Individual"
        ]
        relative = next(
            n for n in individuals if n.full_name == "John Public"
        )
        assert_family(self, relative)
        associate = next(
            n for n in individuals if n.full_name == "Sam Side"
        )
        assert_restricted(self, associate)
        labels = {r["label"] for r in enr.created_relationships}
        self.assertTrue({"HAS_PHONE", "HAS_EMAIL", "LIVES_AT", "RELATED_TO"} <= labels)
        subject = next(
            n for n in individuals if n.full_name == "Jane Q Public"
        )
        self.assertEqual(subject.birth_date, "1985-03")

    def test_ftn_enriches_subject(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_ftn.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-ftn", mock.calls)
        self.assertTrue(enr.created_nodes)
        assert_provenance(self, enr)

    def test_imll_creates_license_and_unrestricted_spouse(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_imll.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-imll", mock.calls)
        licenses = [n for n in enr.created_nodes if type(n).__name__ == "License"]
        self.assertEqual(len(licenses), 1)
        spouse = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "John Doe"
        )
        # A spouse is family: unrestricted (Mat, 2026-12-01).
        assert_family(self, spouse)
        # Marriage licenses record legal names for both applicants.
        self.assertEqual(spouse.legal_name, "John Doe")
        self.assertEqual(spouse.legal_name_source, "marriage_license")
        subject = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "Jane Q Public"
        )
        self.assertEqual(subject.legal_name, "Jane Q Public")
        self.assertEqual(subject.legal_name_source, "marriage_license")
        labels = {r["label"] for r in enr.created_relationships}
        self.assertIn("MARRIED_TO", labels)
        self.assertIn("HOLDS_LICENSE", labels)

    def test_mycase_creates_courtcase(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_mycase.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-mycase", mock.calls)
        cases = [n for n in enr.created_nodes if type(n).__name__ == "CourtCase"]
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0].case_number, "84D01-2001-CC-000001")
        assert_provenance(self, enr)

    def test_beacon_creates_parcel_and_restricts_coowner(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_beacon.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-beacon-name", mock.calls)
        locations = [n for n in enr.created_nodes if type(n).__name__ == "Location"]
        self.assertTrue(locations)
        self.assertEqual(locations[0].parcel_id, "84-06-02-154-003.000-002")
        coowners = [
            n for n in enr.created_nodes
            if type(n).__name__ == "Individual"
            and getattr(n, "full_name", "") not in ("Jane Q Public",)
        ]
        for co in coowners:
            assert_restricted(self, co)
        assert_provenance(self, enr)

    def test_merge_returns_canonical(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_merge.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-merge", mock.calls)
        self.assertEqual(len(enr._results), 1)
        self.assertEqual(enr._results[0].full_name, "Jane Q Public")

    def test_flm_summary_retired_no_document(self) -> None:
        # Track H3: the free-form FLM narrative role is retired in favor
        # of the user-initiated LLM dossier. The enricher writes nothing
        # and ends incomplete pointing at Build dossier.
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_flm_summary.py",
            [authorized_individual()], mock,
        )
        self.assertNotIn("FLM", mock.calls)
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertEqual(docs, [])
        self.assertEqual(enr.created_nodes, [])
        self.assertEqual(enr._job_outcome["status"], "incomplete")
        self.assertIn("Build dossier", enr._job_outcome["reason"])

    def test_unauthorized_individual_never_reaches_host(self) -> None:
        paths = [
            "enrichers/individual/individual_to_tps.py",
            "enrichers/individual/individual_to_ftn.py",
            "enrichers/individual/individual_to_imll.py",
            "enrichers/individual/individual_to_mycase.py",
            "enrichers/individual/individual_to_beacon.py",
            "enrichers/individual/individual_to_merge.py",
            "enrichers/individual/individual_to_flm_summary.py",
        ]
        for path in paths:
            with self.subTest(path=path):
                mock = HostMock()
                enr = run_enricher(path, [restricted_individual()], mock)
                self.assertEqual(mock.calls, [], f"{path} called host for restricted input")
                self.assertEqual(enr.created_nodes, [])

    def test_family_member_input_reaches_host(self) -> None:
        # Relatives are unrestricted: a family_member input enriches.
        mock = HostMock()
        relative = T["Individual"](
            full_name="John Public", first_name="John", last_name="Public",
            investigation_role="family_member", enrichment_allowed=True,
        )
        enr = run_enricher(
            "enrichers/individual/individual_to_tps.py", [relative], mock
        )
        self.assertIn("/trigger-tps", mock.calls)
        self.assertTrue(enr.created_nodes)

    def test_associate_input_never_reaches_host(self) -> None:
        mock = HostMock()
        associate = T["Individual"](
            full_name="Sam Side", first_name="Sam", last_name="Side",
            investigation_role="associate", enrichment_allowed=False,
        )
        enr = run_enricher(
            "enrichers/individual/individual_to_tps.py", [associate], mock
        )
        self.assertEqual(mock.calls, [])
        self.assertEqual(enr.created_nodes, [])

    def test_missing_role_is_fail_closed(self) -> None:
        mock = HostMock()
        bare = T["Individual"](
            full_name="Jane Q Public", first_name="Jane", last_name="Public"
        )
        enr = run_enricher(
            "enrichers/individual/individual_to_tps.py", [bare], mock
        )
        self.assertEqual(mock.calls, [])
        self.assertEqual(enr.created_nodes, [])

    def test_host_failure_yields_no_output(self) -> None:
        for mode in ("http500", "error_payload"):
            with self.subTest(mode=mode):
                mock = HostMock()
                mock.mode = mode
                enr = run_enricher(
                    "enrichers/individual/individual_to_tps.py",
                    [authorized_individual()], mock,
                )
                self.assertEqual(enr._results, [] if enr._results is None else enr._results)
                created_individuals = [
                    n for n in enr.created_nodes
                    if type(n).__name__ == "Individual"
                    and getattr(n, "full_name", "") not in ("Jane Q Public",)
                ]
                self.assertEqual(created_individuals, [])

    def test_host_failure_ends_incomplete_not_silent_success(self) -> None:
        """Host 5xx: source unchecked -> incomplete job outcome.

        Regression (Track I live proof): TPS/ThatsThem jobs
        closed succeeded with zero changes when the host lookup
        failed or the gate found no match.
        """
        cases = (
            ("enrichers/individual/individual_to_tps.py", "TPS"),
            ("enrichers/individual/individual_to_thatsthem.py",
             "That's Them"),
            ("enrichers/individual/individual_to_anywho.py", "AnyWho"),
            ("enrichers/individual/individual_to_ftn.py", "FTN"),
        )
        for path, label in cases:
            with self.subTest(enricher=path):
                mock = HostMock()
                mock.mode = "http500"
                enr = run_enricher(path, [authorized_individual()], mock)
                outcome = getattr(enr, "_job_outcome", None) or {}
                self.assertEqual(outcome.get("status"), "incomplete")
                self.assertIn(label, outcome.get("sources_unchecked") or [])
                self.assertIn("host lookup failed", outcome.get("reason", ""))

    def test_gate_no_match_ends_incomplete(self) -> None:
        """Gate verifies nobody: incomplete + leads, no fan-out."""
        mock = HostMock()
        original = HOST_RESPONSES["/trigger-thatsthem"]
        HOST_RESPONSES["/trigger-thatsthem"] = {
            "chosen": None,
            "candidates": [],
            "verification": {
                "verified": False,
                "ambiguous": False,
                "leads": [],
                "candidate_verdicts": [],
            },
        }
        try:
            enr = run_enricher(
                "enrichers/individual/individual_to_thatsthem.py",
                [authorized_individual()], mock,
            )
        finally:
            HOST_RESPONSES["/trigger-thatsthem"] = original
        outcome = getattr(enr, "_job_outcome", None) or {}
        self.assertEqual(outcome.get("status"), "incomplete")
        self.assertIn("That's Them", outcome.get("sources_checked") or [])


class IdentifierEnricherTests(unittest.TestCase):
    def _run_phone_tps_with_graph(
        self, graph: Any, response: Dict[str, Any]
    ) -> Any:
        """Run phone_to_tps against a custom graph + host response."""
        cls = harness.load_enricher("enrichers/phone/phone_to_tps.py")
        mock = HostMock()
        HANDLES["host_api_client"].post = mock.post
        original = HOST_RESPONSES["/trigger-tps-phone"]
        HOST_RESPONSES["/trigger-tps-phone"] = response
        try:
            enricher = cls()

            class _GS:
                def get_sketch_graph(self) -> Any:
                    return graph

            enricher._graph_service = _GS()
            results = asyncio.run(
                enricher.execute([T["Phone"](number="+18128414949")])
            )
            enricher._results = results
            return enricher
        finally:
            HOST_RESPONSES["/trigger-tps-phone"] = original

    def _holder_graph(self) -> Any:
        """Kenny owns +18128414949 (reported 2019); lived Terre Haute
        2019-2021, now Indianapolis."""
        import types as _types

        nodes = [
            _graph_node("1", "Individual", {
                "full_name": "Kenny Ingram", "birth_date": "1991-08",
                "age": 35, "investigation_role": "primary_subject",
                "enrichment_allowed": True, "source": "tps",
                "collected_at": "2026-12-01T10:00:00Z",
            }),
            _graph_node("2", "Phone", {
                "number": "+18128414949", "source": "tps",
                "collected_at": "2026-12-01T10:00:00Z",
            }),
            _graph_node("3", "Location", {
                "address": "2550 N 6th St", "city": "Terre Haute",
                "state": "IN", "zip": "47804", "source": "tps",
                "collected_at": "2026-12-01T10:00:00Z",
            }),
            _graph_node("4", "Location", {
                "address": "1 Current Way", "city": "Indianapolis",
                "state": "IN", "zip": "46201", "source": "tps",
                "collected_at": "2026-12-01T10:00:00Z",
            }),
        ]
        edges = [
            _graph_edge("1", "2", "HAS_PHONE", {
                "source": "tps", "last_reported": "2019-05",
            }),
            _graph_edge("1", "3", "LIVED_AT", {
                "source": "tps", "valid_from": "2019-01",
                "valid_until": "2021-12",
            }),
            _graph_edge("1", "4", "LIVES_AT", {
                "source": "tps", "is_current": True,
            }),
        ]
        return _types.SimpleNamespace(nodes=nodes, edges=edges)

    def _holder_response(self, th_start: str, th_end: str) -> Dict[str, Any]:
        """TPS phone reverse: current holder is a different person."""
        return {
            "match_found": True,
            "person": {
                "name": "Carol Holder",
                "born": "March 1967",
                "age": 59,
                "phones": [
                    {"number": "8128414949", "last_reported": "Nov 2026"},
                    {"number": "2695896161", "last_reported": "Oct 2026"},
                ],
                "emails": ["carol@example.com"],
                "current_address": {
                    "street": "897 Michigan Ave", "city": "Battle Creek",
                    "state": "MI", "zip": "49014",
                },
                "previous_addresses": [{
                    "street": "1 Old St", "city": "Terre Haute",
                    "state": "IN", "zip": "47802",
                    "reported_period": {
                        "start": th_start, "end": th_end,
                        "raw": f"({th_start} - {th_end})",
                    },
                }],
                "possible_relatives": [{"name": "Holder Relative", "age": 40}],
                "possible_associates": [{"name": "Holder Associate", "age": 44}],
            },
            "candidates": [
                {"name": "Carol Holder", "age": 59,
                 "current_city": "Battle Creek", "current_state": "MI",
                 "prior_locations": ["Terre Haute, IN"],
                 "relatives_preview": [], "detail_url": "https://tps.example/carol"},
                {"name": "Kenny Ingram", "age": 35,
                 "current_city": "Terre Haute", "current_state": "IN",
                 "prior_locations": [], "relatives_preview": [],
                 "detail_url": "https://tps.example/kenny"},
            ],
        }

    def test_phone_holder_non_overlapping_no_fanout(self) -> None:
        # Holder lived in Terre Haute 2008-2012; subject 2019-2021.
        # Number last reported for subject 2019, holder current.
        # Sequential tenure + disjoint residence = number reuse.
        enr = self._run_phone_tps_with_graph(
            self._holder_graph(),
            self._holder_response("Jan 2008", "Dec 2012"),
        )
        holder = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "Carol Holder"
        )
        assert_restricted(self, holder)
        self.assertEqual(holder.temporal_relevance, "non_overlapping")
        self.assertEqual(holder.holder_kind, "current")
        # No fan-out of the holder's record.
        names = {getattr(n, "full_name", "") for n in enr.created_nodes}
        self.assertNotIn("Holder Relative", names)
        self.assertNotIn("Holder Associate", names)
        labels = {r["label"] for r in enr.created_relationships}
        self.assertNotIn("RELATED_TO", labels)
        self.assertNotIn("ASSOCIATED_WITH", labels)
        self.assertNotIn("POSSIBLE_CONNECTION", labels)
        has_phone = next(
            r for r in enr.created_relationships if r["label"] == "HAS_PHONE"
        )
        self.assertEqual(has_phone["properties"].get("holder_kind"), "current")
        self.assertEqual(has_phone["properties"].get("last_reported"), "2026-11")
        self.assertEqual(
            has_phone["properties"].get("temporal_relevance"), "non_overlapping"
        )

    def test_phone_holder_overlapping_flagged_not_fanned(self) -> None:
        # Holder lived in Terre Haute 2020-2023, overlapping the
        # subject's 2019-2021 residence: flag for review, still no
        # fan-out of her record.
        enr = self._run_phone_tps_with_graph(
            self._holder_graph(),
            self._holder_response("Jan 2020", "Dec 2023"),
        )
        holder = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "Carol Holder"
        )
        self.assertEqual(holder.temporal_relevance, "temporal_overlap")
        names = {getattr(n, "full_name", "") for n in enr.created_nodes}
        self.assertNotIn("Holder Relative", names)
        # No direct person-to-person edge for a shared number: the
        # holder is flagged for review instead, and the connection
        # shows through the Phone node.
        labels = {r["label"] for r in enr.created_relationships}
        self.assertNotIn("POSSIBLE_CONNECTION", labels)
        self.assertTrue(holder.needs_review)
        self.assertIn("shared phone", holder.review_reason)

    def test_phone_holder_already_in_graph_still_holder(self) -> None:
        # Regression (Charlene Cosby): the holder already has a
        # HAS_PHONE edge from an earlier import. Matching herself
        # must not trigger owner mode while an authorized subject
        # owner exists.
        import types as _types

        graph = self._holder_graph()
        graph.nodes.append(_graph_node("5", "Individual", {
            "full_name": "Carol Holder", "birth_date": "1967-03",
            "age": 59, "investigation_role": "related_person",
            "enrichment_allowed": False, "source": "tps",
            "collected_at": "2026-12-01T10:00:00Z",
        }))
        graph.edges.append(_graph_edge("5", "2", "HAS_PHONE", {
            "source": "tps", "last_reported": "2021-04",
        }))
        enr = self._run_phone_tps_with_graph(
            graph, self._holder_response("Jan 2020", "Dec 2023")
        )
        holder = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "Carol Holder"
        )
        self.assertEqual(holder.temporal_relevance, "temporal_overlap")
        names = {getattr(n, "full_name", "") for n in enr.created_nodes}
        self.assertNotIn("Holder Relative", names)
        labels = {r["label"] for r in enr.created_relationships}
        self.assertNotIn("POSSIBLE_CONNECTION", labels)
        self.assertTrue(holder.needs_review)

    def test_phone_owner_verified_full_fanout(self) -> None:
        # Wave2 graph: Jane owns the number and is the authorized
        # subject; TPS returns Jane herself -> full fan-out.
        mock = HostMock()
        enr = run_wave2_graph_enricher(
            "enrichers/phone/phone_to_tps.py",
            [T["Phone"](number="8125550100")], mock,
        )
        labels = {r["label"] for r in enr.created_relationships}
        self.assertIn("RELATED_TO", labels)
        john = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "John Public"
        )
        assert_family(self, john)
        lived = [
            r for r in enr.created_relationships if r["label"] == "LIVED_AT"
        ]
        self.assertTrue(lived)

    def test_phone_discovery_imports_no_relatives(self) -> None:
        # No graph owner: discovery fan-out (identifiers/addresses),
        # never the discovered person's relatives/associates.
        mock = HostMock()
        enr = run_enricher(
            "enrichers/phone/phone_to_tps.py",
            [T["Phone"](number="8125550100")], mock,
        )
        labels = {r["label"] for r in enr.created_relationships}
        self.assertNotIn("RELATED_TO", labels)
        self.assertNotIn("ASSOCIATED_WITH", labels)
        names = {getattr(n, "full_name", "") for n in enr.created_nodes}
        self.assertNotIn("John Public", names)
        self.assertIn("HAS_PHONE", labels)

    def test_phone_tps_reverse_restricts_owner(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/phone/phone_to_tps.py",
            [T["Phone"](number="8125550100")], mock,
        )
        self.assertIn("/trigger-tps-phone", mock.calls)
        owner = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "Jane Q Public"
        )
        assert_restricted(self, owner)
        assert_provenance(self, enr)

    def test_phoneinfoga_enriches_phone(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/phone/phone_to_phoneinfoga.py",
            [T["Phone"](number="8125550100")], mock,
        )
        self.assertIn("/trigger-phoneinfoga", mock.calls)
        phones = [n for n in enr.created_nodes if type(n).__name__ == "Phone"]
        self.assertTrue(any(p.number == "+18125550100" for p in phones))

    def test_email_tps_reverse_restricts_owner(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/email/email_to_tps.py",
            [T["Email"](email="jane@example.com")], mock,
        )
        self.assertIn("/trigger-tps-email", mock.calls)
        owner = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "Jane Q Public"
        )
        assert_restricted(self, owner)

    def test_email_blackbird_creates_accounts(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/email/email_to_blackbird.py",
            [T["Email"](email="jane@example.com")], mock,
        )
        self.assertIn("/trigger-blackbird", mock.calls)
        accounts = [
            n for n in enr.created_nodes if type(n).__name__ == "SocialAccount"
        ]
        self.assertEqual(len(accounts), 1)
        assert_provenance(self, enr)

    def test_email_holehe_creates_websites(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/email/email_to_holehe.py",
            [T["Email"](email="jane@example.com")], mock,
        )
        self.assertIn("/trigger-holehe", mock.calls)
        sites = [n for n in enr.created_nodes if type(n).__name__ == "Website"]
        self.assertEqual(len(sites), 1)
        self.assertEqual(sites[0].url, "https://example.com")

    def test_location_tps_residents_restricted(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/location/location_to_tps.py",
            [T["Location"](address="1 Main St", city="Terre Haute", state="IN", zip="47805", country="US")], mock,
        )
        self.assertIn("/trigger-tps-address", mock.calls)
        residents = [
            n for n in enr.created_nodes if type(n).__name__ == "Individual"
        ]
        self.assertEqual(len(residents), 2)
        for resident in residents:
            assert_restricted(self, resident)

    def test_location_beacon_creates_parcel(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/location/location_to_beacon.py",
            [T["Location"](address="1911 Spang Ave", city="Terre Haute", state="IN", zip="47805", country="US")], mock,
        )
        self.assertIn("/trigger-beacon-address", mock.calls)
        locations = [n for n in enr.created_nodes if type(n).__name__ == "Location"]
        self.assertTrue(locations)
        assert_provenance(self, enr)

    def test_username_enrichers_create_accounts(self) -> None:
        for path, endpoint in [
            ("enrichers/username/username_to_sherlock.py", "/trigger-sherlock"),
            ("enrichers/username/username_to_maigret.py", "/trigger-maigret"),
            ("enrichers/username/username_to_tookie.py", "/trigger-tookie"),
            ("enrichers/username/username_to_blackbird.py", "/trigger-blackbird"),
        ]:
            with self.subTest(path=path):
                mock = HostMock()
                enr = run_enricher(path, [T["Username"](value="janeq")], mock)
                self.assertIn(endpoint, mock.calls)
                accounts = [
                    n for n in enr.created_nodes
                    if type(n).__name__ == "SocialAccount"
                ]
                self.assertEqual(len(accounts), 1)
                assert_provenance(self, enr)

    def test_courtcase_flm_docket_creates_document(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/courtcase/courtcase_to_flm_docket.py",
            [T["CourtCase"](case_number="84D01-2001-CC-000001")], mock,
        )
        self.assertIn("/trigger-mycase-case", mock.calls)
        self.assertIn("FLM", mock.calls)
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertTrue(docs or enr._results)

    def test_courtcase_flm_docs_creates_document(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/courtcase/courtcase_to_flm_docs.py",
            [T["CourtCase"](case_number="84D01-2001-CC-000001")], mock,
        )
        self.assertIn("/trigger-mycase-docs", mock.calls)
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertTrue(docs or enr._results)

    def test_identifier_host_failure_no_crash(self) -> None:
        mock = HostMock()
        mock.mode = "http500"
        enr = run_enricher(
            "enrichers/phone/phone_to_tps.py",
            [T["Phone"](number="8125550100")], mock,
        )
        self.assertEqual(enr.created_nodes, [])


def _graph_node(nid: str, ntype: str, props: Dict[str, Any]) -> Any:
    import types as _types

    return _types.SimpleNamespace(
        id=nid, nodeType=ntype, nodeProperties=dict(props)
    )


def _graph_edge(source: str, target: str, label: str, props: Dict[str, Any] | None = None) -> Any:
    import types as _types

    return _types.SimpleNamespace(
        source=source, target=target, label=label, properties=props or {}
    )


def sample_graph() -> Any:
    """Small sketch graph: Jane + family + contact + case + document."""
    import types as _types

    nodes = [
        _graph_node("1", "Individual", {
            "full_name": "Jane Q Public", "birth_date": "1985-03", "age": 41,
            "investigation_role": "primary_subject", "enrichment_allowed": True,
            "photo_url": "https://images.findagrave.com/photos/jane.jpg",
            "source": "tps", "collected_at": "2026-12-01T10:00:00Z",
        }),
        _graph_node("2", "Individual", {
            "full_name": "John Public", "birth_date": "1983",
            "investigation_role": "family_member", "enrichment_allowed": True,
            "source": "tps", "collected_at": "2026-12-01T10:00:00Z",
        }),
        _graph_node("3", "Phone", {
            "number": "+18125550100", "carrier": "EXAMPLE WIRELESS",
            "source": "tps", "collected_at": "2026-12-01T10:00:00Z",
        }),
        _graph_node("4", "Email", {
            "email": "jane@example.com", "source": "tps",
            "collected_at": "2026-12-01T10:00:00Z",
        }),
        _graph_node("5", "Location", {
            "address": "1 Main St", "city": "Terre Haute", "state": "IN",
            "zip": "47805", "source": "tps",
            "collected_at": "2026-12-01T10:00:00Z",
        }),
        _graph_node("6", "CourtCase", {
            "case_number": "84D01-2001-CC-000001", "case_type": "Civil Collection",
            "filing_date": "2020-01-15", "source": "mycase",
            "collected_at": "2026-12-01T11:00:00Z",
        }),
        _graph_node("7", "Website", {
            "url": "https://github.com", "title": "GitHub",
            "account_fields": '{"joined": "Feb 8, 2023"}',
            "source": "behindtheemail", "collected_at": "2026-12-01T12:00:00Z",
        }),
        _graph_node("8", "Document", {
            "title": "Zehef profile: jane@example.com", "doc_type": "Email Profile",
            "description": '{"gravatar": {"photos": ["https://2.gravatar.com/avatar/abc"]}}',
            "source": "zehef", "collected_at": "2026-12-01T12:30:00Z",
        }),
    ]
    edges = [
        _graph_edge("1", "2", "RELATED_TO", {
            "relationship": "spouse", "relationship_basis": "stated",
            "source": "tps", "collected_at": "2026-12-01T10:00:00Z",
        }),
        _graph_edge("1", "3", "HAS_PHONE", {"source": "tps"}),
        _graph_edge("1", "4", "HAS_EMAIL", {"source": "tps"}),
        _graph_edge("1", "5", "LIVES_AT", {
            "source": "tps", "valid_from": "2019-06",
        }),
        _graph_edge("1", "6", "PARTY_TO", {"source": "mycase"}),
        _graph_edge("4", "7", "REGISTERED_ON", {"source": "behindtheemail"}),
        _graph_edge("4", "8", "HAS_PROFILE", {"source": "zehef"}),
    ]
    return _types.SimpleNamespace(nodes=nodes, edges=edges)


def run_graph_enricher(path: str, inputs: List[Any], mock: HostMock) -> Any:
    """Run an enricher with the sample sketch graph injected."""
    cls = harness.load_enricher(path)
    HANDLES["host_api_client"].post = mock.post
    enricher = cls()

    class _GS:
        def get_sketch_graph(self) -> Any:
            return sample_graph()

    enricher._graph_service = _GS()
    results = asyncio.run(enricher.execute(list(inputs)))
    enricher._results = results
    return enricher


class Wave1EnricherTests(unittest.TestCase):
    """Wave 1 enrichers (2026-12-01): people search, email/phone
    discovery, photos, dossier, timeline."""

    def test_findagrave_family_unrestricted_and_document(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_findagrave.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-findagrave", mock.calls)
        assert_provenance(self, enr)
        individuals = [
            n for n in enr.created_nodes if type(n).__name__ == "Individual"
        ]
        spouse = next(n for n in individuals if n.full_name == "John Public")
        assert_family(self, spouse)
        labels = {r["label"] for r in enr.created_relationships}
        self.assertTrue({"BURIED_AT", "RELATED_TO", "HAS_MEMORIAL"} <= labels)
        subject = next(n for n in individuals if n.full_name == "Jane Q Public")
        self.assertTrue(subject.is_deceased)

    def test_findagrave_restricted_never_reaches_host(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_findagrave.py",
            [restricted_individual()], mock,
        )
        self.assertNotIn("/trigger-findagrave", mock.calls)
        self.assertEqual(enr.created_nodes, [])

    def test_thatsthem_partial_addresses_and_family(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_thatsthem.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-thatsthem", mock.calls)
        assert_provenance(self, enr)
        individuals = [
            n for n in enr.created_nodes if type(n).__name__ == "Individual"
        ]
        relative = next(n for n in individuals if n.full_name == "John Public")
        assert_family(self, relative)
        associate = next(n for n in individuals if n.full_name == "Sam Side")
        assert_restricted(self, associate)
        locations = [n for n in enr.created_nodes if type(n).__name__ == "Location"]
        self.assertEqual(len(locations), 2)
        labels = {r["label"] for r in enr.created_relationships}
        self.assertTrue({"LIVES_AT", "LIVED_AT", "HAS_RECORD"} <= labels)
        subject = next(n for n in individuals if n.full_name == "Jane Q Public")
        self.assertEqual(subject.birth_date, "1985-03")
        # Masked identifiers land as structured partials on the subject.
        partial_phones = json.loads(subject.partial_phones)
        self.assertEqual(partial_phones[0]["pattern"], "812555????")
        self.assertEqual(partial_phones[0]["sources"], ["thatsthem"])
        partial_emails = json.loads(subject.partial_emails)
        self.assertEqual(partial_emails[0]["domain"], "example.com")
        # The host payload carried the subject's known identifiers.
        payload = mock.payloads["/trigger-thatsthem"]
        self.assertIn("known_phones", payload)
        self.assertIn("known_partial_phones", payload)

    def test_thatsthem_restricted_never_reaches_host(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_thatsthem.py",
            [restricted_individual()], mock,
        )
        self.assertNotIn("/trigger-thatsthem", mock.calls)

    def test_document_obituary_fans_out_family(self) -> None:
        mock = HostMock()
        doc = T["Document"](
            title="Obituary: James Doe",
            description="James Doe died. He is survived by his son Jon Doe and daughter Jane Smith.",
        )
        enr = run_enricher(
            "enrichers/document/document_to_obituary.py", [doc], mock,
        )
        self.assertIn("/trigger-obituary-parse", mock.calls)
        individuals = [
            n for n in enr.created_nodes if type(n).__name__ == "Individual"
        ]
        names = {n.full_name for n in individuals}
        self.assertTrue({"James Doe", "Jon Doe", "Jane Smith"} <= names)
        for n in individuals:
            if n.full_name in ("Jon Doe", "Jane Smith"):
                assert_family(self, n)
        labels = {r["label"] for r in enr.created_relationships}
        self.assertIn("DOCUMENTS", labels)

    def test_phone_validator_writes_carrier_and_document(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/phone/phone_to_validator.py",
            [T["Phone"](number="8125550100")], mock,
        )
        self.assertIn("/trigger-phone-validate", mock.calls)
        phones = [n for n in enr.created_nodes if type(n).__name__ == "Phone"]
        self.assertEqual(len(phones), 1)
        self.assertEqual(phones[0].number, "+18125550100")
        self.assertEqual(phones[0].carrier, "EXAMPLE WIRELESS")
        labels = {r["label"] for r in enr.created_relationships}
        self.assertIn("HAS_VALIDATION", labels)
        assert_provenance(self, enr)

    def test_phone_variants_creates_websites(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/phone/phone_to_variants.py",
            [T["Phone"](number="8125550100")], mock,
        )
        self.assertIn("/trigger-phone-variants", mock.calls)
        sites = [n for n in enr.created_nodes if type(n).__name__ == "Website"]
        self.assertEqual(len(sites), 1)
        labels = {r["label"] for r in enr.created_relationships}
        self.assertIn("FOUND_ON", labels)

    def test_behindtheemail_services_and_profile(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/email/email_to_behindtheemail.py",
            [T["Email"](email="jane@example.com")], mock,
        )
        self.assertIn("/trigger-behindtheemail", mock.calls)
        sites = [n for n in enr.created_nodes if type(n).__name__ == "Website"]
        self.assertEqual(len(sites), 2)  # GitHub service + Spotify has-account
        labels = {r["label"] for r in enr.created_relationships}
        self.assertTrue({"REGISTERED_ON", "HAS_PROFILE"} <= labels)
        assert_provenance(self, enr)

    def test_zehef_profiles_usernames_and_breaches(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/email/email_to_zehef.py",
            [T["Email"](email="jane@example.com")], mock,
        )
        self.assertIn("/trigger-zehef", mock.calls)
        sites = [n for n in enr.created_nodes if type(n).__name__ == "Website"]
        self.assertGreaterEqual(len(sites), 2)
        users = [n for n in enr.created_nodes if type(n).__name__ == "Username"]
        self.assertEqual(len(users), 1)
        self.assertEqual(users[0].value, "janeq")
        labels = {r["label"] for r in enr.created_relationships}
        self.assertTrue({"REGISTERED_ON", "HAS_USERNAME", "HAS_PROFILE"} <= labels)

    def test_whatsmyname_creates_accounts(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/username/username_to_whatsmyname.py",
            [T["Username"](value="janeq")], mock,
        )
        self.assertIn("/trigger-whatsmyname", mock.calls)
        accounts = [
            n for n in enr.created_nodes if type(n).__name__ == "SocialAccount"
        ]
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0].platform, "GitLab")
        assert_provenance(self, enr)

    def test_dossier_builds_sourced_document(self) -> None:
        mock = HostMock()
        enr = run_graph_enricher(
            "enrichers/individual/individual_to_dossier.py",
            [authorized_individual()], mock,
        )
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertEqual(len(docs), 1)
        self.assertIn("# Dossier: Jane Q Public", docs[0].description)
        self.assertIn("John Public", docs[0].description)
        self.assertIn("+18125550100", docs[0].description)
        self.assertIn("84D01-2001-CC-000001", docs[0].description)
        labels = {r["label"] for r in enr.created_relationships}
        self.assertIn("HAS_DOSSIER", labels)

    def test_timeline_builds_dated_events(self) -> None:
        mock = HostMock()
        enr = run_graph_enricher(
            "enrichers/individual/individual_to_timeline.py",
            [authorized_individual()], mock,
        )
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertEqual(len(docs), 1)
        self.assertIn("# Timeline: Jane Q Public", docs[0].description)
        self.assertIn("1985-03", docs[0].description)  # birth
        self.assertIn("2020-01-15", docs[0].description)  # court filing
        self.assertIn("Feb 8, 2023", docs[0].description)  # account join
        labels = {r["label"] for r in enr.created_relationships}
        self.assertIn("HAS_TIMELINE", labels)

    def test_photos_collects_from_graph(self) -> None:
        mock = HostMock()
        enr = run_graph_enricher(
            "enrichers/individual/individual_to_photos.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-photo-collect", mock.calls)
        # Photos are first-class Image nodes now, not a Document.
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertEqual(docs, [])
        images = [n for n in enr.created_nodes if type(n).__name__ == "Image"]
        self.assertTrue(images)
        labels = {r["label"] for r in enr.created_relationships}
        self.assertIn("HAS_IMAGE", labels)
        subjects = [
            n for n in enr.created_nodes
            if type(n).__name__ == "Individual" and n.full_name == "Jane Q Public"
        ]
        self.assertTrue(subjects)
        self.assertEqual(
            subjects[0].photo_url, "https://images.findagrave.com/photos/jane.jpg"
        )
        self.assertEqual(subjects[0].nodeImage, subjects[0].photo_url)
        self.assertIsNone(enr._job_outcome)

    def test_wave1_host_failure_no_crash(self) -> None:
        mock = HostMock()
        mock.mode = "http500"
        enr = run_enricher(
            "enrichers/email/email_to_zehef.py",
            [T["Email"](email="jane@example.com")], mock,
        )
        self.assertEqual(enr.created_nodes, [])


def wave2_family_graph() -> Any:
    """Graph for family-graph/co-residence tests.

    Jane (41) -> parent Mary (70) -> child Tim (38); Jane -> spouse
    John (45) -> parent Ruth (72). Co-residents at location 5:
    Sam Side (30), Old Timer (75). John also lives at location 5.
    """
    import types as _types

    nodes = [
        _graph_node("1", "Individual", {
            "full_name": "Jane Q Public", "birth_date": "1985-03", "age": 41,
            "investigation_role": "primary_subject", "enrichment_allowed": True,
            "photo_url": "https://images.findagrave.com/photos/jane.jpg",
            "source": "tps", "collected_at": "2026-12-01T10:00:00Z",
        }),
        _graph_node("2", "Individual", {
            "full_name": "John Public", "age": 45,
            "investigation_role": "family_member", "enrichment_allowed": True,
            "source": "tps", "collected_at": "2026-12-01T10:00:00Z",
        }),
        _graph_node("3", "Phone", {
            "number": "+18125550100", "source": "tps",
            "collected_at": "2026-12-01T10:00:00Z",
        }),
        _graph_node("4", "Email", {
            "email": "jane@example.com", "source": "tps",
            "collected_at": "2026-12-01T10:00:00Z",
        }),
        _graph_node("5", "Location", {
            "address": "1 Main St", "city": "Terre Haute", "state": "IN",
            "zip": "47805", "source": "tps",
            "collected_at": "2026-12-01T10:00:00Z",
        }),
        _graph_node("6", "Individual", {
            "full_name": "Mary Public", "age": 70,
            "investigation_role": "family_member", "enrichment_allowed": True,
            "source": "obituary", "collected_at": "2026-12-01T10:00:00Z",
        }),
        _graph_node("7", "Individual", {
            "full_name": "Tim Public", "age": 38,
            "investigation_role": "family_member", "enrichment_allowed": True,
            "source": "obituary", "collected_at": "2026-12-01T10:00:00Z",
        }),
        _graph_node("8", "Individual", {
            "full_name": "Ruth Doe", "age": 72,
            "investigation_role": "family_member", "enrichment_allowed": True,
            "source": "obituary", "collected_at": "2026-12-01T10:00:00Z",
        }),
        _graph_node("9", "Individual", {
            "full_name": "Sam Side", "age": 30,
            "investigation_role": "associate", "enrichment_allowed": False,
            "source": "tps", "collected_at": "2026-12-01T10:00:00Z",
        }),
        _graph_node("10", "Individual", {
            "full_name": "Old Timer", "age": 75,
            "investigation_role": "related_person", "enrichment_allowed": False,
            "source": "tps", "collected_at": "2026-12-01T10:00:00Z",
        }),
    ]
    edges = [
        _graph_edge("1", "2", "RELATED_TO", {
            "relationship": "spouse", "relationship_basis": "stated", "source": "tps",
        }),
        _graph_edge("1", "3", "HAS_PHONE", {"source": "tps"}),
        _graph_edge("1", "4", "HAS_EMAIL", {"source": "tps"}),
        _graph_edge("1", "5", "LIVES_AT", {"source": "tps", "valid_from": "2019"}),
        _graph_edge("1", "6", "RELATED_TO", {
            "relationship": "parent", "relationship_basis": "stated", "source": "obituary",
        }),
        _graph_edge("6", "7", "RELATED_TO", {
            "relationship": "child", "relationship_basis": "stated", "source": "obituary",
        }),
        _graph_edge("2", "8", "RELATED_TO", {
            "relationship": "parent", "relationship_basis": "stated", "source": "obituary",
        }),
        _graph_edge("9", "5", "LIVES_AT", {"source": "tps", "valid_from": "2021"}),
        _graph_edge("10", "5", "LIVED_AT", {
            "source": "tps", "valid_from": "2015", "valid_until": "2018",
        }),
    ]
    return _types.SimpleNamespace(nodes=nodes, edges=edges)


def run_wave2_graph_enricher(path: str, inputs: List[Any], mock: HostMock) -> Any:
    """Run an enricher with the Wave 2 family graph injected."""
    cls = harness.load_enricher(path)
    HANDLES["host_api_client"].post = mock.post
    enricher = cls()

    class _GS:
        def get_sketch_graph(self) -> Any:
            return wave2_family_graph()

    enricher._graph_service = _GS()
    results = asyncio.run(enricher.execute(list(inputs)))
    enricher._results = results
    return enricher


class Wave2EnricherTests(unittest.TestCase):
    def test_anywho_addresses_years_family_partial_doc(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_anywho.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-anywho", mock.calls)
        assert_provenance(self, enr)
        locations = [n for n in enr.created_nodes if type(n).__name__ == "Location"]
        self.assertEqual(len(locations), 1)
        lives = [r for r in enr.created_relationships if r["label"] in ("LIVES_AT", "LIVED_AT")]
        self.assertTrue(lives)
        self.assertEqual(lives[0]["properties"].get("valid_from"), "2019")
        self.assertEqual(lives[0]["properties"].get("valid_until"), "2026")
        relative = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "John Public"
        )
        assert_family(self, relative)
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertIn("phone_prefixes_partial", docs[0].description)
        phones = [n for n in enr.created_nodes if type(n).__name__ == "Phone"]
        self.assertEqual(phones, [])

    def test_anywho_restricted_never_reaches_host(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_anywho.py",
            [restricted_individual()], mock,
        )
        self.assertEqual(mock.calls, [])
        self.assertEqual(enr.created_nodes, [])

    # --- person-verification gate (wrong-person regression) ---

    def test_anywho_unverified_writes_nothing(self) -> None:
        original = HOST_RESPONSES["/trigger-anywho"]
        HOST_RESPONSES["/trigger-anywho"] = {
            "candidates": [{"name": "Jane Q Public", "score": 0.45}],
            "chosen": None,
            "verification": {
                "verified": False, "ambiguous": False,
                "chosen_verdict": None,
                "candidate_verdicts": [{
                    "verified": False, "score": 0.45,
                    "name_agreement": "exact", "corroborators": [],
                    "rejects": [],
                    "reasons": ["name agrees but no corroborating fact — not verified"],
                }],
            },
            "search_url": "https://www.anywho.com/people/jane+public",
        }
        try:
            mock = HostMock()
            subject = authorized_individual()
            enr = run_enricher(
                "enrichers/individual/individual_to_anywho.py",
                [subject], mock,
            )
        finally:
            HOST_RESPONSES["/trigger-anywho"] = original
        self.assertIn("/trigger-anywho", mock.calls)
        # No fan-out: the only write is the candidate-leads
        # Document (evidence), and the job ends incomplete.
        non_doc = [
            n for n in enr.created_nodes
            if type(n).__name__ != "Document"
        ]
        self.assertEqual(non_doc, [])
        self.assertEqual(
            [type(n).__name__ for n in enr.created_nodes], ["Document"]
        )
        outcome = getattr(enr, "_job_outcome", None) or {}
        self.assertEqual(outcome.get("status"), "incomplete")
        # Only the leads-Document link may be written.
        self.assertTrue(all(
            r.get("label") == "HAS_RECORD"
            for r in enr.created_relationships
        ))
        self.assertIsNone(subject.age)
        # The host payload carried subject facts for the gate.
        self.assertIn("subject_facts", mock.payloads["/trigger-anywho"])

    def test_anywho_chosen_without_verification_writes_nothing(self) -> None:
        # Fail-closed: a chosen candidate with no verification
        # block (older host build) must not fan out.
        original = HOST_RESPONSES["/trigger-anywho"]
        unverified = dict(original)
        unverified.pop("verification", None)
        HOST_RESPONSES["/trigger-anywho"] = unverified
        try:
            mock = HostMock()
            enr = run_enricher(
                "enrichers/individual/individual_to_anywho.py",
                [authorized_individual()], mock,
            )
        finally:
            HOST_RESPONSES["/trigger-anywho"] = original
        self.assertEqual(enr.created_nodes, [])
        self.assertEqual(enr.created_relationships, [])

    def test_anywho_verified_document_records_verification(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_anywho.py",
            [authorized_individual()], mock,
        )
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertIn("identity_verification", docs[0].description)
        self.assertIn("city_state", docs[0].description)

    def test_tps_selection_required_writes_nothing(self) -> None:
        original = HOST_RESPONSES["/trigger-tps"]
        HOST_RESPONSES["/trigger-tps"] = {
            "match_found": False,
            "match_status": "selection_required",
            "person": {},
            "verification": {
                "verified": False, "ambiguous": True,
                "chosen_verdict": None, "candidate_verdicts": [],
            },
        }
        try:
            mock = HostMock()
            subject = authorized_individual()
            enr = run_enricher(
                "enrichers/individual/individual_to_tps.py",
                [subject], mock,
            )
        finally:
            HOST_RESPONSES["/trigger-tps"] = original
        self.assertIn("/trigger-tps", mock.calls)
        self.assertEqual(enr.created_nodes, [])
        self.assertEqual(enr.created_relationships, [])
        self.assertIsNone(subject.birth_date)

    def test_ftn_no_verified_match_writes_nothing(self) -> None:
        original = HOST_RESPONSES["/trigger-ftn"]
        HOST_RESPONSES["/trigger-ftn"] = {
            "status": "no_verified_match",
            "candidates": [{"name": "Jane Q Public", "age": 60}],
            "verification": {
                "verified": False, "ambiguous": False,
                "chosen_verdict": None,
                "candidate_verdicts": [{
                    "verified": False, "score": 0.45,
                    "name_agreement": "exact", "corroborators": [],
                    "rejects": ["age_conflict"],
                    "reasons": ["age conflict: subject 41 vs candidate 60"],
                }],
            },
        }
        try:
            mock = HostMock()
            enr = run_enricher(
                "enrichers/individual/individual_to_ftn.py",
                [authorized_individual()], mock,
            )
        finally:
            HOST_RESPONSES["/trigger-ftn"] = original
        self.assertIn("/trigger-ftn", mock.calls)
        # No fan-out: only the candidate-leads Document is
        # written, and the job ends incomplete.
        non_doc = [
            n for n in enr.created_nodes
            if type(n).__name__ != "Document"
        ]
        self.assertEqual(non_doc, [])
        outcome = getattr(enr, "_job_outcome", None) or {}
        self.assertEqual(outcome.get("status"), "incomplete")
        self.assertTrue(all(
            r.get("label") == "HAS_RECORD"
            for r in enr.created_relationships
        ))

    def test_idcrawl_family_candidates_usernames(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_idcrawl.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-idcrawl", mock.calls)
        assert_provenance(self, enr)
        relative = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "John Public"
        )
        assert_family(self, relative)
        accounts = [n for n in enr.created_nodes if type(n).__name__ == "SocialAccount"]
        self.assertEqual(len(accounts), 2)
        for acct in accounts:
            self.assertTrue(getattr(acct, "candidate", False))
        acct_edges = [r for r in enr.created_relationships if r["label"] == "HAS_ACCOUNT"]
        self.assertTrue(all(
            r["properties"].get("information_classification") == "inferred"
            and r["properties"].get("needs_review")
            for r in acct_edges
        ))
        usernames = [n for n in enr.created_nodes if type(n).__name__ == "Username"]
        self.assertEqual({u.value for u in usernames}, {"janeq", "jane.public"})

    def test_nuwber_phones_dob_family(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_nuwber.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-nuwber", mock.calls)
        assert_provenance(self, enr)
        phones = [n for n in enr.created_nodes if type(n).__name__ == "Phone"]
        self.assertEqual([p.number for p in phones], ["812-555-0100"])
        subject = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "Jane Q Public"
        )
        self.assertEqual(subject.birth_date, "1985-03-04")
        spouse = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "John Public"
        )
        assert_family(self, spouse)
        rel_edges = [r for r in enr.created_relationships if r["label"] == "RELATED_TO"]
        self.assertTrue(any(
            r["properties"].get("relationship") == "spouse" for r in rel_edges
        ))

    def test_nuwber_blocked_writes_nothing(self) -> None:
        mock = HostMock()
        mock.mode = "error_payload"
        enr = run_enricher(
            "enrichers/individual/individual_to_nuwber.py",
            [authorized_individual()], mock,
        )
        self.assertEqual(enr.created_nodes, [])

    def test_legacy_obituary_fanout(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_legacy.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-legacy", mock.calls)
        assert_provenance(self, enr)
        labels = {r["label"] for r in enr.created_relationships}
        self.assertIn("HAS_OBITUARY", labels)
        self.assertIn("DOCUMENTS", labels)
        self.assertIn("RELATED_TO", labels)
        deceased = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "James Doe"
        )
        self.assertTrue(deceased.is_deceased)
        assert_family(self, deceased)
        jane = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "Jane Smith"
        )
        assert_family(self, jane)
        self.assertEqual(jane.maiden_name, "Doe")

    def test_deepfind_candidates(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/username/username_to_deepfind.py",
            [T["Username"](value="janeq")], mock,
        )
        self.assertIn("/trigger-deepfind", mock.calls)
        accounts = [n for n in enr.created_nodes if type(n).__name__ == "SocialAccount"]
        self.assertEqual(len(accounts), 2)
        self.assertTrue(all(getattr(a, "candidate", False) for a in accounts))

    def test_social_profile_enrichers(self) -> None:
        cases = [
            ("enrichers/username/username_to_tiktok.py", "TikTok", "followers"),
            ("enrichers/username/username_to_instagram.py", "Instagram", "post_count"),
            ("enrichers/username/username_to_x.py", "X (Twitter)", "joined"),
        ]
        for path, platform, prop in cases:
            with self.subTest(path=path):
                mock = HostMock()
                enr = run_enricher(path, [T["Username"](value="janeq")], mock)
                self.assertIn("/trigger-social-profile", mock.calls)
                accounts = [n for n in enr.created_nodes if type(n).__name__ == "SocialAccount"]
                self.assertEqual(len(accounts), 1)
                self.assertEqual(accounts[0].platform, platform)
                self.assertTrue(getattr(accounts[0], prop, None))
                assert_provenance(self, enr)
                labels = {r["label"] for r in enr.created_relationships}
                self.assertIn("HAS_PROFILE", labels)

    def test_bluesky_profile(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/username/username_to_bluesky.py",
            [T["Username"](value="janeq.bsky.social")], mock,
        )
        self.assertIn("/trigger-bluesky", mock.calls)
        accounts = [n for n in enr.created_nodes if type(n).__name__ == "SocialAccount"]
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0].did, "did:plc:abc123")
        self.assertEqual(accounts[0].photo_url, "https://cdn.example/janeq.jpg")

    def test_github_emails(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/username/username_to_github_emails.py",
            [T["Username"](value="janeq")], mock,
        )
        self.assertIn("/trigger-github-emails", mock.calls)
        emails = [n for n in enr.created_nodes if type(n).__name__ == "Email"]
        self.assertEqual(len(emails), 2)
        noreply = next(e for e in emails if "noreply" in e.email)
        self.assertTrue(noreply.noreply)
        accounts = [n for n in enr.created_nodes if type(n).__name__ == "SocialAccount"]
        self.assertEqual(accounts[0].platform, "GitHub")
        assert_provenance(self, enr)

    def test_email_permutations_candidates(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_email_permutations.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-email-permutations", mock.calls)
        emails = [n for n in enr.created_nodes if type(n).__name__ == "Email"]
        self.assertEqual([e.email for e in emails], ["jane.public@example.com"])
        self.assertTrue(emails[0].candidate)
        edges = [r for r in enr.created_relationships if r["label"] == "HAS_EMAIL"]
        self.assertEqual(
            edges[0]["properties"].get("information_classification"), "inferred"
        )
        self.assertTrue(edges[0]["properties"].get("needs_review"))

    def test_permutations_restricted_blocked(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_email_permutations.py",
            [restricted_individual()], mock,
        )
        self.assertEqual(mock.calls, [])
        self.assertEqual(enr.created_nodes, [])

    def test_xposedornot_and_hibp_documents(self) -> None:
        for path, endpoint, count in [
            ("enrichers/email/email_to_xposedornot.py", "/trigger-xposedornot", 2),
            ("enrichers/email/email_to_hibp.py", "/trigger-hibp", 1),
        ]:
            with self.subTest(path=path):
                mock = HostMock()
                enr = run_enricher(path, [T["Email"](email="jane@example.com")], mock)
                self.assertIn(endpoint, mock.calls)
                docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
                self.assertEqual(len(docs), 1)
                self.assertEqual(docs[0].breach_count, count)
                assert_provenance(self, enr)

    def test_hibp_error_writes_nothing(self) -> None:
        mock = HostMock()
        mock.mode = "error_payload"
        enr = run_enricher(
            "enrichers/email/email_to_hibp.py",
            [T["Email"](email="jane@example.com")], mock,
        )
        self.assertEqual(enr.created_nodes, [])

    def test_socialscan_username_and_email(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/username/username_to_socialscan.py",
            [T["Username"](value="janeq")], mock,
        )
        self.assertIn("/trigger-socialscan", mock.calls)
        accounts = [n for n in enr.created_nodes if type(n).__name__ == "SocialAccount"]
        self.assertEqual([a.platform for a in accounts], ["GitHub"])

        mock = HostMock()
        enr = run_enricher(
            "enrichers/email/email_to_socialscan.py",
            [T["Email"](email="jane@example.com")], mock,
        )
        usernames = [n for n in enr.created_nodes if type(n).__name__ == "Username"]
        self.assertEqual([u.value for u in usernames], ["janeq"])

    def test_dorks_graph_targets(self) -> None:
        mock = HostMock()
        enr = run_wave2_graph_enricher(
            "enrichers/individual/individual_to_dorks.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-dorks", mock.calls)
        sites = [n for n in enr.created_nodes if type(n).__name__ == "Website"]
        self.assertEqual(len(sites), 2)
        labels = {r["label"] for r in enr.created_relationships}
        self.assertIn("FOUND_ON", labels)
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertIn("jane@example.com", docs[0].description)
        self.assertIn("google consent wall", docs[0].description)

    def test_records_directory(self) -> None:
        mock = HostMock()
        enr = run_wave2_graph_enricher(
            "enrichers/individual/individual_to_records.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-records-directory", mock.calls)
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertEqual(len(docs), 1)
        self.assertIn("Indiana MyCase", docs[0].description)

    def test_reverse_image_individual_and_document(self) -> None:
        mock = HostMock()
        enr = run_wave2_graph_enricher(
            "enrichers/individual/individual_to_reverse_image.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-reverse-image", mock.calls)
        sites = [n for n in enr.created_nodes if type(n).__name__ == "Website"]
        self.assertEqual(len(sites), 2)
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertIn("lens.google.com", docs[0].description)

        mock = HostMock()
        enr = run_enricher(
            "enrichers/document/document_to_reverse_image.py",
            [T["Document"](title="Photo", source_url="https://images.findagrave.com/photos/jane.jpg")],
            mock,
        )
        self.assertIn("/trigger-reverse-image", mock.calls)
        sites = [n for n in enr.created_nodes if type(n).__name__ == "Website"]
        self.assertEqual(len(sites), 2)

    def test_exif_document_and_gps(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/document/document_to_exif.py",
            [T["Document"](title="Photo", source_url="https://images.findagrave.com/photos/jane.jpg")],
            mock,
        )
        self.assertIn("/trigger-exif", mock.calls)
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        meta = next(d for d in docs if d.title.startswith("EXIF metadata"))
        self.assertEqual(meta.serial, "123456789")
        self.assertEqual(meta.thumbnail_phash, "abcd1234abcd1234")
        locations = [n for n in enr.created_nodes if type(n).__name__ == "Location"]
        self.assertEqual(len(locations), 1)
        self.assertAlmostEqual(locations[0].latitude, 39.4667)
        labels = {r["label"] for r in enr.created_relationships}
        self.assertIn("TAKEN_AT", labels)
        assert_provenance(self, enr)

    def test_prior_holder_flags_shared_place(self) -> None:
        mock = HostMock()
        enr = run_wave2_graph_enricher(
            "enrichers/phone/phone_to_prior_holder.py",
            [T["Phone"](number="8125550100")], mock,
        )
        self.assertIn("/trigger-tps-phone", mock.calls)
        holders = [
            n for n in enr.created_nodes
            if type(n).__name__ == "Individual"
            and getattr(n, "full_name", "") in ("Bob Prior", "Carol Elsewhere")
        ]
        self.assertEqual(len(holders), 2)
        for holder in holders:
            assert_restricted(self, holder)
        # No direct person-to-person edge: the overlapping holder
        # is flagged for review; the connection shows through the
        # Phone node in the Review tab's shared-identifier items.
        labels = {r["label"] for r in enr.created_relationships}
        self.assertNotIn("POSSIBLE_CONNECTION", labels)
        bob = next(h for h in holders if h.full_name == "Bob Prior")
        self.assertTrue(bob.needs_review)
        self.assertIn("Terre Haute", bob.review_reason)

    def test_family_graph_composes_kinship(self) -> None:
        mock = HostMock()
        enr = run_wave2_graph_enricher(
            "enrichers/individual/individual_to_family_graph.py",
            [authorized_individual()], mock,
        )
        self.assertEqual(mock.calls, [])  # harvest-only, no host call
        composed = [
            r for r in enr.created_relationships
            if r["label"] == "RELATED_TO"
            and r["properties"].get("information_classification") == "inferred"
        ]
        by_name = {r["to"].full_name: r["properties"].get("relationship") for r in composed}
        self.assertEqual(by_name.get("Tim Public"), "sibling")
        self.assertEqual(by_name.get("Ruth Doe"), "parent-in-law")
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertEqual(len(docs), 1)
        self.assertIn("## Siblings", docs[0].description)
        self.assertIn("Tim Public", docs[0].description)
        tim = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "Tim Public"
        )
        assert_family(self, tim)

    def test_coresidence_inferences(self) -> None:
        mock = HostMock()
        enr = run_wave2_graph_enricher(
            "enrichers/individual/individual_to_coresidence.py",
            [authorized_individual()], mock,
        )
        self.assertEqual(mock.calls, [])
        inferred = {
            r["to"].full_name: r["properties"].get("relationship")
            for r in enr.created_relationships
            if r["label"] == "RELATED_TO"
        }
        # Sam Side (30, different surname, overlapping) -> spouse/partner.
        self.assertEqual(inferred.get("Sam Side"), "possible spouse/partner")
        # Old Timer lived there 2015-2018, Jane from 2019: no overlap.
        self.assertNotIn("Old Timer", inferred)
        # John already has a stated spouse edge: never overwritten.
        self.assertNotIn("John Public", inferred)
        sam_edge = next(
            r for r in enr.created_relationships
            if getattr(r["to"], "full_name", "") == "Sam Side"
        )
        self.assertTrue(sam_edge["properties"].get("needs_review"))
        self.assertIn("co-residence", sam_edge["properties"].get("inference_basis", ""))

    def test_mycase_children_inference(self) -> None:
        original = HOST_RESPONSES["/trigger-mycase"]
        HOST_RESPONSES["/trigger-mycase"] = {
            "processed": [{
                "case_number": "84D01-2001-DC-000002",
                "status": "Open", "court": "Vigo Superior Court 1",
                "filing_date": "2020-02-01",
                "case_type": "Dissolution with Children",
                "parties": ["Jane Q Public", "John Doe"],
                "party_details": [
                    {"name": "PUBLIC, JANE Q", "role": "Petitioner"},
                    {"name": "DOE, JOHN", "role": "Respondent"},
                ],
                "charges": [],
                "docket_text": "Child support worksheet filed. Parenting time order entered.",
                "detail_url": "https://mycase.example/case/2",
            }]
        }
        try:
            mock = HostMock()
            enr = run_enricher(
                "enrichers/individual/individual_to_mycase.py",
                [authorized_individual()], mock,
            )
        finally:
            HOST_RESPONSES["/trigger-mycase"] = original
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertEqual(len(docs), 1)
        self.assertIn("Possible minor children", docs[0].title)
        self.assertIn("DC (dissolution with children)", docs[0].description)
        married = [r for r in enr.created_relationships if r["label"] == "MARRIED_TO"]
        self.assertEqual(len(married), 1)
        self.assertTrue(married[0]["properties"].get("possible_children"))
        # Court party names are legal names (source of truth).
        subject = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "Jane Q Public"
        )
        self.assertEqual(subject.legal_name, "Jane Q Public")
        self.assertEqual(subject.legal_name_source, "mycase")
        spouse = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "John Doe"
        )
        self.assertEqual(spouse.legal_name, "John Doe")
        self.assertEqual(spouse.legal_name_source, "mycase")
        # No invented child nodes.
        children = [
            n for n in enr.created_nodes
            if getattr(n, "is_minor", False)
        ]
        self.assertEqual(children, [])

    def test_mycase_named_child_party_restricted(self) -> None:
        original = HOST_RESPONSES["/trigger-mycase"]
        HOST_RESPONSES["/trigger-mycase"] = {
            "processed": [{
                "case_number": "84D01-2001-DC-000003",
                "status": "Open", "court": "Vigo Superior Court 1",
                "filing_date": "2020-03-01",
                "case_type": "Dissolution with Children",
                "parties": ["Jane Q Public", "John Doe", "Kid Doe"],
                "party_details": [
                    {"name": "PUBLIC, JANE Q", "role": "Petitioner"},
                    {"name": "DOE, JOHN", "role": "Respondent"},
                    {"name": "DOE, KID", "role": "Minor Child"},
                ],
                "charges": [], "docket_text": "",
                "detail_url": "https://mycase.example/case/3",
            }]
        }
        try:
            mock = HostMock()
            enr = run_enricher(
                "enrichers/individual/individual_to_mycase.py",
                [authorized_individual()], mock,
            )
        finally:
            HOST_RESPONSES["/trigger-mycase"] = original
        child = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "Kid Doe"
        )
        assert_restricted(self, child)
        self.assertTrue(child.is_minor)

    def test_wave2_restricted_inputs_never_reach_host(self) -> None:
        paths = [
            "enrichers/individual/individual_to_idcrawl.py",
            "enrichers/individual/individual_to_nuwber.py",
            "enrichers/individual/individual_to_legacy.py",
            "enrichers/individual/individual_to_dorks.py",
            "enrichers/individual/individual_to_records.py",
            "enrichers/individual/individual_to_reverse_image.py",
        ]
        for path in paths:
            with self.subTest(path=path):
                mock = HostMock()
                enr = run_wave2_graph_enricher(path, [restricted_individual()], mock)
                self.assertEqual(mock.calls, [])
                self.assertEqual(enr.created_nodes, [])

    def test_wave2_host_failure_no_crash(self) -> None:
        for path, inputs in [
            ("enrichers/individual/individual_to_anywho.py", [authorized_individual()]),
            ("enrichers/username/username_to_deepfind.py", [T["Username"](value="janeq")]),
            ("enrichers/email/email_to_hibp.py", [T["Email"](email="jane@example.com")]),
        ]:
            with self.subTest(path=path):
                mock = HostMock()
                mock.mode = "http500"
                enr = run_enricher(path, inputs, mock)
                self.assertEqual(enr.created_nodes, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
