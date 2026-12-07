"""Source-record URL persistence for graph nodes (Track I1).

When an enricher creates nodes from a source record (a
TruePeopleSearch profile, a That's Them record card, a court
case page, ...), the record's canonical URL is stored on every
created node so later runs can go straight to the correct record
instead of searching again — searching re-opens the wrong-person
matching risk the person-verification gate exists to close.

Three properties carry the URLs:

* ``source_url`` — the primary record URL for the node (the
  record the node itself was read from; for identifier nodes
  such as Phone/Email/Location, the person record that reported
  them).
* ``source_urls`` — every distinct record URL that has reported
  the node, unioned across writes and merges (a native string
  list, like ``sources``).
* ``source_url_by_enricher`` — map of enricher name (or source
  id) to the record URL that enricher should direct-fetch for
  this node. Stored as a JSON string, like ``seed_anchors``,
  because Neo4j properties cannot hold dicts; readers accept
  both the JSON string and a real dict.

Direct-fetch contract: when an enricher runs on a node carrying
a stored URL for that enricher's source, the enricher fetches
the URL directly and skips search/candidate matching — but the
person-verification gate still runs against the fetched record.
A contradicting record is rejected and the URL is flagged
``source_url_suspect`` so it is never direct-fetched again
until an investigator clears it.

This module is pure (stdlib only) so the core, the enrichers
(through ``osint_common`` wrappers), the merge paths, and the
backfill all share one implementation.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import urlparse

# Source id -> host fragments that identify that source's record
# URLs. Used to decide whether a bare ``source_url`` belongs to
# the enricher asking for a direct fetch.
SOURCE_HOSTS: Dict[str, Sequence[str]] = {
    "truepeoplesearch": ("truepeoplesearch.com",),
    "tps": ("truepeoplesearch.com",),
    "thatsthem": ("thatsthem.com",),
    "anywho": ("anywho.com",),
    "idcrawl": ("idcrawl.com",),
    "familytreenow": ("familytreenow.com",),
    "ftn": ("familytreenow.com",),
    "nuwber": ("nuwber.com",),
    "fastpeoplesearch": ("fastpeoplesearch.com",),
    "judyrecords": ("judyrecords.com",),
    "judy": ("judyrecords.com",),
    "mycase": ("courts.in.gov", "mycase"),
    "imll": ("marriage", "license"),
    "findagrave": ("findagrave.com",),
    "legacy": ("legacy.com",),
    "emailrep": ("emailrep.io",),
    "beacon": ("beacon.schneidercorp.com",),
}

# Source id -> the enricher that owns direct-fetch for it. Used
# by the backfill to key URLs recovered from record Documents.
ENRICHER_BY_SOURCE: Dict[str, str] = {
    "truepeoplesearch": "individual_to_tps",
    "tps": "individual_to_tps",
    "thatsthem": "individual_to_thatsthem",
    "anywho": "individual_to_anywho",
    "idcrawl": "individual_to_idcrawl",
    "familytreenow": "individual_to_ftn",
    "ftn": "individual_to_ftn",
    "nuwber": "individual_to_nuwber",
    "fastpeoplesearch": "individual_to_fastpeoplesearch",
    "judyrecords": "individual_to_judyrecords",
    "judy": "individual_to_judyrecords",
    "mycase": "individual_to_mycase",
    "imll": "individual_to_imll",
    "findagrave": "individual_to_findagrave",
    "legacy": "individual_to_legacy",
    "emailrep": "email_to_emailrep",
}

SOURCE_BY_ENRICHER: Dict[str, str] = {}
for _src, _enr in ENRICHER_BY_SOURCE.items():
    SOURCE_BY_ENRICHER.setdefault(_enr, _src)

_URL_KEYS = (
    "detail_url", "record_url", "profile_url", "url",
    "source_url", "memorial_url", "case_url",
)


def _now_iso() -> str:
    """Current UTC time as an ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat()


def normalize_source_url(value: Any) -> Optional[str]:
    """Normalize a candidate record URL, or return None.

    Accepts absolute http(s) URLs only (relative paths are the
    caller's to absolutize against the source base). Fragments
    are dropped; the URL is otherwise preserved verbatim so a
    stored URL fetches exactly the record it came from.
    """
    if not value or not isinstance(value, str):
        return None
    url = value.strip()
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return url.split("#", 1)[0]


def parse_source_urls(value: Any) -> List[str]:
    """Coerce a stored ``source_urls`` value to a URL list.

    Tolerates the native list form, a JSON-string list, the
    legacy ``{label: url}`` dict form, and a bare string.
    """
    urls: List[str] = []

    def _add(raw: Any) -> None:
        url = normalize_source_url(raw)
        if url and url not in urls:
            urls.append(url)

    if value is None:
        return urls
    if isinstance(value, dict):
        for raw in value.values():
            _add(raw)
        return urls
    if isinstance(value, (list, tuple)):
        for raw in value:
            _add(raw)
        return urls
    if isinstance(value, str):
        text = value.strip()
        if text.startswith(("[", "{")):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            if parsed is not None:
                return parse_source_urls(parsed)
        _add(text)
    return urls


def parse_source_url_by_enricher(value: Any) -> Dict[str, str]:
    """Coerce a stored ``source_url_by_enricher`` value to a dict."""
    out: Dict[str, str] = {}
    data = value
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            data = json.loads(value)
        except ValueError:
            return out
    if isinstance(data, dict):
        for key, raw in data.items():
            url = normalize_source_url(raw)
            if key and url:
                out[str(key)] = url
    return out


def dump_source_url_by_enricher(mapping: Dict[str, str]) -> str:
    """Serialize the by-enricher map for graph storage (JSON)."""
    return json.dumps(dict(sorted(mapping.items())))


def attach_source_url(
    props: Dict[str, Any],
    url: Any,
    enricher: Optional[str] = None,
    source: Optional[str] = None,
    primary: bool = True,
    own_record: bool = True,
) -> bool:
    """Attach a record URL to a property dict, in place.

    ``source_urls`` always unions. ``source_url`` becomes the
    new URL when ``primary`` is true (this record is the node's
    main source record) or when no primary is stored yet.
    ``source_url_by_enricher`` gains an entry only when
    ``own_record`` is true — the URL is the record page *of
    this node* for that enricher, so a later run may
    direct-fetch it. Identifier nodes created from a person
    record pass ``own_record=False``: they keep the URL as
    provenance without claiming the person page as their own
    direct-fetch target.

    Returns:
        True when any stored value changed.
    """
    normalized = normalize_source_url(url)
    if not normalized:
        return False
    changed = False
    urls = parse_source_urls(props.get("source_urls"))
    if normalized not in urls:
        urls.append(normalized)
        changed = True
    if urls:
        if props.get("source_urls") != urls:
            props["source_urls"] = urls
            changed = True
    current_primary = normalize_source_url(props.get("source_url"))
    if primary or not current_primary:
        if current_primary != normalized:
            props["source_url"] = normalized
            changed = True
    if own_record:
        key = enricher or source
        if key:
            mapping = parse_source_url_by_enricher(
                props.get("source_url_by_enricher")
            )
            if mapping.get(str(key)) != normalized:
                mapping[str(key)] = normalized
                props["source_url_by_enricher"] = (
                    dump_source_url_by_enricher(mapping)
                )
                changed = True
    return changed


def union_source_url_props(
    existing: Dict[str, Any], incoming: Dict[str, Any]
) -> Dict[str, Any]:
    """Union the source-URL properties of two property dicts.

    Returns a new dict carrying only the URL properties
    (``source_url``, ``source_urls``,
    ``source_url_by_enricher`` and the suspect flags) merged
    losslessly: URL lists union, by-enricher maps merge with
    the incoming side winning per key, the primary URL prefers
    the incoming value, and a suspect flag survives when either
    side carries it for a URL still present.
    """
    urls = parse_source_urls(existing.get("source_urls"))
    for url in parse_source_urls(incoming.get("source_urls")):
        if url not in urls:
            urls.append(url)
    for side in (existing, incoming):
        primary = normalize_source_url(side.get("source_url"))
        if primary and primary not in urls:
            urls.append(primary)
    mapping = parse_source_url_by_enricher(
        existing.get("source_url_by_enricher")
    )
    mapping.update(
        parse_source_url_by_enricher(incoming.get("source_url_by_enricher"))
    )
    merged: Dict[str, Any] = {}
    primary = normalize_source_url(incoming.get("source_url")) or (
        normalize_source_url(existing.get("source_url"))
    )
    if primary:
        merged["source_url"] = primary
    if urls:
        merged["source_urls"] = urls
    if mapping:
        merged["source_url_by_enricher"] = dump_source_url_by_enricher(mapping)
    for side in (incoming, existing):
        suspect_url = normalize_source_url(side.get("source_url_suspect_url"))
        if _truthy(side.get("source_url_suspect")) and (
            not suspect_url or suspect_url in urls
        ):
            merged["source_url_suspect"] = True
            if suspect_url:
                merged["source_url_suspect_url"] = suspect_url
            if side.get("source_url_suspect_reason"):
                merged["source_url_suspect_reason"] = side[
                    "source_url_suspect_reason"
                ]
            if side.get("source_url_suspect_at"):
                merged["source_url_suspect_at"] = side["source_url_suspect_at"]
            break
    return merged


def _truthy(value: Any) -> bool:
    """True for bool True, 1, or a true-ish string."""
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return value == 1 and not isinstance(value, bool)


def url_matches_source(url: str, source: Optional[str]) -> bool:
    """True when a URL's host identifies it as ``source``'s record."""
    if not source:
        return False
    hosts = SOURCE_HOSTS.get(str(source).strip().lower())
    if not hosts:
        return False
    host = (urlparse(url).netloc or "").lower()
    path = (urlparse(url).path or "").lower()
    return any(fragment in host or fragment in path for fragment in hosts)


def direct_url_for(
    props: Dict[str, Any],
    enricher: Optional[str] = None,
    source: Optional[str] = None,
) -> Optional[str]:
    """The stored URL an enricher may direct-fetch for a node.

    Resolution order: ``source_url_by_enricher[enricher]``,
    then ``[source]``, then a bare ``source_url`` whose host
    matches the source (covers nodes written before the
    by-enricher map existed, including legacy ``tps_url`` for
    TPS). A URL flagged suspect is never returned.
    """
    mapping = parse_source_url_by_enricher(
        props.get("source_url_by_enricher")
    )
    candidates: List[Optional[str]] = []
    if enricher:
        candidates.append(mapping.get(str(enricher)))
    if source:
        candidates.append(mapping.get(str(source)))
        mapped_enricher = ENRICHER_BY_SOURCE.get(str(source).strip().lower())
        if mapped_enricher:
            candidates.append(mapping.get(mapped_enricher))
    if enricher:
        mapped_source = SOURCE_BY_ENRICHER.get(str(enricher))
        if mapped_source:
            candidates.append(mapping.get(mapped_source))
    suspect = _truthy(props.get("source_url_suspect"))
    suspect_url = normalize_source_url(props.get("source_url_suspect_url"))
    for candidate in candidates:
        url = normalize_source_url(candidate)
        if url and not (suspect and (not suspect_url or suspect_url == url)):
            return url
    primary = normalize_source_url(props.get("source_url"))
    if primary and url_matches_source(primary, source or (
        SOURCE_BY_ENRICHER.get(str(enricher)) if enricher else None
    )):
        if not (suspect and (not suspect_url or suspect_url == primary)):
            return primary
    # Legacy TPS property, written before the by-enricher map.
    if (source or "").strip().lower() in ("tps", "truepeoplesearch") or (
        enricher == "individual_to_tps"
    ):
        raw_legacy = props.get("tps_url")
        if isinstance(raw_legacy, str) and raw_legacy.strip().startswith(
            "/find/person/"
        ):
            raw_legacy = (
                "https://www.truepeoplesearch.com" + raw_legacy.strip()
            )
        legacy = normalize_source_url(raw_legacy)
        if legacy and not (suspect and suspect_url == legacy):
            return legacy
    return None


def mark_source_url_suspect(
    props: Dict[str, Any], url: Any, reason: str
) -> None:
    """Flag a stored URL as suspect after a gate rejection.

    The URL stays on the node (evidence is never deleted), but
    :func:`direct_url_for` will not return it again until an
    investigator clears the flag.
    """
    props["source_url_suspect"] = True
    normalized = normalize_source_url(url)
    if normalized:
        props["source_url_suspect_url"] = normalized
    props["source_url_suspect_reason"] = str(reason or "")[:500]
    props["source_url_suspect_at"] = _now_iso()


def clear_source_url_suspect(props: Dict[str, Any]) -> None:
    """Clear the suspect flag (investigator action)."""
    for key in (
        "source_url_suspect", "source_url_suspect_url",
        "source_url_suspect_reason", "source_url_suspect_at",
    ):
        props.pop(key, None)


def record_url_from_result(result: Any) -> Optional[str]:
    """Canonical record URL from a host/scraper result dict.

    Checks, in order: top-level record keys, the chosen
    candidate, the person dict, and the first case/record —
    the shapes the people-search, court, and memorial
    scrapers return. Relative URLs are rejected here; scrapers
    absolutize before returning.
    """
    if not isinstance(result, dict):
        return None
    for key in ("record_url", "detail_url", "direct_url"):
        url = normalize_source_url(result.get(key))
        if url:
            return url
    chosen = result.get("chosen")
    if isinstance(chosen, dict):
        for key in _URL_KEYS:
            url = normalize_source_url(chosen.get(key))
            if url:
                return url
    person = result.get("person")
    if isinstance(person, dict):
        for key in _URL_KEYS:
            url = normalize_source_url(person.get(key))
            if url:
                return url
    selected = result.get("selected")
    if isinstance(selected, dict):
        for key in _URL_KEYS:
            url = normalize_source_url(selected.get(key))
            if url:
                return url
    for list_key in ("cases", "records", "processed"):
        items = result.get(list_key)
        if isinstance(items, list) and items and isinstance(items[0], dict):
            for key in _URL_KEYS:
                url = normalize_source_url(items[0].get(key))
                if url:
                    return url
    return normalize_source_url(result.get("url"))


def direct_fetch_log_message(
    source_label: str, url: str, verified: bool
) -> str:
    """Standard log line for a direct-fetch run (job outcome audit)."""
    return (
        f"[{source_label}] direct_fetch=true url={url} "
        f"verified={'true' if verified else 'false'}"
    )


_CASE_NUMBER_RE = re.compile(r"\b\d{2}[A-Z]\d{2}-\d{4}-[A-Z]{2}-\d+\b")


def case_number_from_url(url: Any) -> Optional[str]:
    """Indiana case number embedded in a MyCase URL, if present."""
    if not isinstance(url, str):
        return None
    m = _CASE_NUMBER_RE.search(url)
    return m.group(0) if m else None
