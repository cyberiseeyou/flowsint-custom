"""Flowsint enricher: photo collector (T148).

Input: an Individual (primary subject or family member). Gathers
photo candidates from the graph (memorial photos, Gravatar/GitHub
avatars, profile photos on linked accounts, Gravatar URLs derived
from every known email), sends them to the host photo collector
(/trigger-photo-collect) which downloads, perceptually hashes,
dedupes, and stores them on the Kali box, then writes each unique
photo as a first-class Image node (HAS_IMAGE) and points the
subject's photo fields + nodeImage at the best one.

Completeness semantics: a run only counts as complete when every
applicable photo source was actually checked. Gravatar needs a
known email, social photos need linked usernames/accounts, and
memorial photos need obituary/grave records for older or deceased
subjects. When a source cannot be checked yet, the job closes
INCOMPLETE with the prerequisite enrichers that would unlock it,
instead of silently succeeding with nothing found.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Individual

try:
    from flowsint_types import Image
except ImportError:  # package __init__ not yet wired for Image
    from flowsint_types.image import Image

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    host_api_post,
    provenance,
    stamp,
    variant_name_forms_for,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.report_builder import (
    collect_anchor_emails,
    collect_photo_candidates,
    extract_emails,
    find_anchor,
    normalize_graph,
)

API_PATH = "/trigger-photo-collect"
SOURCE = "photo-collector"

# Born in or before this year (or age-implied) makes memorial /
# obituary photo sources applicable; mirrors the review service.
_OLDER_BIRTH_YEAR = 1975
_MEMORIAL_MARKERS = ("findagrave", "find_a_grave", "legacy", "memorial", "obituar")

_EMAIL_PREREQUISITES = [
    "individual_to_tps",
    "individual_to_thatsthem",
    "individual_to_email_permutations",
]
_USERNAME_PREREQUISITES = ["individual_to_idcrawl"]
_MEMORIAL_PREREQUISITES = ["individual_to_findagrave", "individual_to_legacy"]


def _birth_year(props: Dict[str, Any]) -> Optional[int]:
    """Best-effort birth year from node properties.

    Args:
        props: Node properties dict.

    Returns:
        Four-digit birth year from ``birth_year`` or ``birth_date``,
        else None.
    """
    raw_year = props.get("birth_year")
    if isinstance(raw_year, int) and 1000 <= raw_year <= 9999:
        return raw_year
    match = re.search(r"(1[89]\d\d|20\d\d)", str(props.get("birth_date") or ""))
    return int(match.group(1)) if match else None


def _is_deceased(props: Dict[str, Any]) -> bool:
    """Whether properties record the person as deceased.

    Args:
        props: Node properties dict.

    Returns:
        True when ``death_date`` is set or ``deceased`` is truthy.
    """
    death = props.get("death_date")
    if death is not None and str(death).strip() not in ("", "[]", "{}"):
        return True
    value = props.get("deceased")
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1")
    return bool(value)


def _memorial_applicable(props: Dict[str, Any]) -> bool:
    """Whether memorial/obituary photo sources apply to a subject.

    Args:
        props: Anchor node properties.

    Returns:
        True for deceased subjects and those born in or before
        1975 (or whose known age implies the same).
    """
    if _is_deceased(props):
        return True
    birth_year = _birth_year(props)
    if birth_year is not None:
        return birth_year <= _OLDER_BIRTH_YEAR
    age = props.get("age")
    if isinstance(age, str) and age.strip().isdigit():
        age = int(age.strip())
    if isinstance(age, int):
        from datetime import datetime, timezone

        return age >= datetime.now(timezone.utc).year - _OLDER_BIRTH_YEAR
    return False


def _neighbors_of(
    anchor_id: str,
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Return normalized neighbor nodes of an anchor.

    Args:
        anchor_id: Element id of the anchor node.
        nodes: Normalized graph nodes.
        edges: Normalized graph edges.

    Returns:
        Neighbor node dicts (both edge directions).
    """
    by_id = {n["id"]: n for n in nodes}
    neighbors: List[Dict[str, Any]] = []
    for edge in edges:
        if edge["source"] == anchor_id and edge["target"] in by_id:
            neighbors.append(by_id[edge["target"]])
        elif edge["target"] == anchor_id and edge["source"] in by_id:
            neighbors.append(by_id[edge["source"]])
    return neighbors


def _has_memorial_evidence(
    anchor: Dict[str, Any],
    neighbors: List[Dict[str, Any]],
    candidates: List[Dict[str, Any]],
) -> bool:
    """Whether memorial photo sources have produced graph evidence.

    Args:
        anchor: Anchor node dict.
        neighbors: Anchor neighbor node dicts.
        candidates: Collected photo candidates.

    Returns:
        True when a candidate came from a memorial source, or a
        linked Document carries memorial markers.
    """
    for cand in candidates:
        source = str(cand.get("source") or "").lower()
        if any(marker in source for marker in _MEMORIAL_MARKERS):
            return True
    for node in [anchor] + neighbors:
        props = node["props"]
        haystacks = (
            str(props.get("source") or "").lower(),
            str(props.get("doc_type") or "").lower(),
            str(props.get("title") or "").lower(),
        )
        if any(marker in text for text in haystacks for marker in _MEMORIAL_MARKERS):
            return True
    return False


# Markers that email-discovery enrichers have already run for a
# person (record documents, source stamps).
_EMAIL_DISCOVERY_MARKERS = (
    "permutation", "thatsthem", "truepeoplesearch", "idcrawl",
    "anywho", "people search", "peoplesearch",
)


def _email_discovery_ran(
    anchor: Optional[Dict[str, Any]], neighbors: List[Dict[str, Any]]
) -> bool:
    """Whether email-discovery tools already ran for this person.

    Evidence: linked record documents from people-search or
    permutation runs, or discovery sources stamped on the anchor.

    Args:
        anchor: Anchor node dict, or None.
        neighbors: Anchor neighbor node dicts.

    Returns:
        True when discovery evidence exists in the graph.
    """
    if anchor is None:
        return False
    haystacks: List[str] = []
    for node in [anchor] + neighbors:
        props = node["props"]
        haystacks.extend([
            str(props.get("source") or "").lower(),
            str(props.get("doc_type") or "").lower(),
            str(props.get("title") or "").lower(),
            str(node.get("label") or "").lower(),
        ])
        sources = props.get("sources")
        if isinstance(sources, list):
            haystacks.extend(str(s).lower() for s in sources)
    return any(
        marker in text for text in haystacks
        for marker in _EMAIL_DISCOVERY_MARKERS
    )


def analyze_photo_prerequisites(
    anchor: Optional[Dict[str, Any]],
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    candidates: List[Dict[str, Any]],
    individual: Any,
) -> Dict[str, Any]:
    """Analyze which photo sources can be checked for one subject.

    A source is *checkable* when the graph already holds the data
    it needs: Gravatar needs a known email, social photos need a
    linked username/account, memorial photos need obituary/grave
    records (applicable to older or deceased subjects). Sources
    that cannot be checked produce prerequisite enricher
    suggestions instead of a silent empty result.

    Args:
        anchor: Normalized anchor node dict, or None when the
            subject was not found in the graph.
        nodes: Normalized graph nodes.
        edges: Normalized graph edges.
        candidates: Photo candidates collected for the subject.
        individual: The enricher input entity (fallback prop source
            when the anchor is missing).

    Returns:
        Dict with has_emails/emails, has_usernames, has_socials,
        has_memorial_or_photo, memorial_applicable,
        sources_checked, sources_unchecked (list of
        {source, reason}), sources_not_applicable, and
        suggested_prerequisites (enricher names, deduped).
    """
    if anchor is not None:
        emails = collect_anchor_emails(anchor["id"], nodes, edges)
        neighbors = _neighbors_of(anchor["id"], nodes, edges)
        props = anchor["props"]
    else:
        emails = extract_emails(getattr(individual, "emails", None))
        emails += [
            e for e in extract_emails(getattr(individual, "email", None))
            if e not in emails
        ]
        neighbors = []
        props = {}

    neighbor_types = {n["type"] for n in neighbors}
    has_usernames = any("username" in t for t in neighbor_types)
    has_socials = any("socialaccount" in t for t in neighbor_types)
    memorial_applicable = _memorial_applicable(props) if anchor else False
    has_memorial = (
        _has_memorial_evidence(anchor, neighbors, candidates)
        if anchor is not None
        else False
    )
    has_photo_prop = bool(
        props.get("photo_url") or props.get("photo_urls")
        or getattr(individual, "photo_url", None)
    )

    checked: List[str] = []
    unchecked: List[Dict[str, str]] = []
    not_applicable: List[str] = []
    prerequisites: List[str] = []

    def suggest(names: List[str]) -> None:
        for name in names:
            if name not in prerequisites:
                prerequisites.append(name)

    if anchor is None:
        unchecked.append({
            "source": "graph_photos",
            "reason": "subject node not found in the graph",
        })
    else:
        checked.append("graph_photos")

    if emails:
        checked.append("gravatar")
    elif _email_discovery_ran(anchor, neighbors):
        # Email discovery already ran and found no addresses:
        # Gravatar has nothing to check, which is a checked
        # source with a negative result, not an unchecked one.
        checked.append("gravatar")
    else:
        unchecked.append({
            "source": "gravatar",
            "reason": "no email addresses known yet",
        })
        suggest(_EMAIL_PREREQUISITES)

    if has_usernames or has_socials:
        checked.append("social_profiles")
    else:
        unchecked.append({
            "source": "social_profiles",
            "reason": "no usernames or social accounts linked yet",
        })
        suggest(_USERNAME_PREREQUISITES)

    if not memorial_applicable:
        not_applicable.append("memorial")
    elif has_memorial:
        checked.append("memorial")
    else:
        unchecked.append({
            "source": "memorial",
            "reason": "no memorial or obituary records checked yet",
        })
        suggest(_MEMORIAL_PREREQUISITES)

    return {
        "has_emails": bool(emails),
        "emails": emails,
        "has_usernames": has_usernames,
        "has_socials": has_socials,
        "has_memorial_or_photo": bool(has_memorial or has_photo_prop),
        "memorial_applicable": memorial_applicable,
        "sources_checked": checked,
        "sources_unchecked": unchecked,
        "sources_not_applicable": not_applicable,
        "suggested_prerequisites": prerequisites,
    }


def decide_photo_outcome(
    analysis: Dict[str, Any],
    photos_found: int,
    collector_error: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Decide whether one subject's photo run is incomplete.

    Args:
        analysis: Output of :func:`analyze_photo_prerequisites`.
        photos_found: Unique photos the collector kept.
        collector_error: Host collector failure text, when the
            collector call itself failed.

    Returns:
        An incomplete-outcome dict for the subject, or None when
        the run is complete (photos found, or every applicable
        source was checked and none had a photo).
    """
    if photos_found > 0:
        return None
    unchecked = analysis.get("sources_unchecked") or []
    if collector_error:
        return {
            "status": "incomplete",
            "reason": f"photo collector unavailable: {collector_error}",
            "sources_checked": analysis.get("sources_checked") or [],
            "sources_unchecked": unchecked,
            "suggested_prerequisites": analysis.get(
                "suggested_prerequisites") or [],
        }
    if not unchecked:
        return None
    reasons = "; ".join(
        f"{entry['source']} ({entry['reason']})" for entry in unchecked
    )
    return {
        "status": "incomplete",
        "reason": f"photo sources not yet checkable: {reasons}",
        "sources_checked": analysis.get("sources_checked") or [],
        "sources_unchecked": unchecked,
        "suggested_prerequisites": analysis.get(
            "suggested_prerequisites") or [],
    }


@flowsint_enricher
class IndividualToPhotosEnricher(Enricher):
    """[Photos] Collect, hash, and dedupe photos of the subject."""

    InputType = Individual
    OutputType = Individual

    def __init__(
        self,
        sketch_id: Optional[str] = None,
        scan_id: Optional[str] = None,
        vault=None,
        params: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            sketch_id=sketch_id,
            scan_id=scan_id,
            params_schema=self.get_params_schema(),
            vault=vault,
            params=params,
        )

    @classmethod
    def required_params(cls) -> bool:
        return False

    @classmethod
    def get_params_schema(cls) -> List[Dict[str, Any]]:
        return []

    @classmethod
    def name(cls) -> str:
        return "individual_to_photos"

    @classmethod
    def category(cls) -> str:
        return "Individual"

    @classmethod
    def key(cls) -> str:
        return "full_name"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep only authorized subjects/family members with a name."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            try:
                assert_enrichment_allowed(item)
            except ValueError as exc:
                Logger.error(self.sketch_id, {"message": str(exc)})
                continue
            if isinstance(item, Individual):
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("full_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, str) and len(item.strip().split()) >= 2:
                cleaned.append(Individual.from_string(item.strip()))
        return cleaned

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Collect graph photo candidates and run the host collector."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        subject_outcomes: List[Dict[str, Any]] = []
        nodes: List[Dict[str, Any]] = []
        edges: List[Dict[str, Any]] = []
        if self._graph_service:
            try:
                nodes, edges = normalize_graph(
                    self._graph_service.get_sketch_graph()
                )
            except Exception as exc:  # noqa: BLE001
                Logger.error(self.sketch_id, {"message": f"[Photos] graph read failed: {exc}"})
        for individual in data:
            candidates: List[Dict[str, Any]] = []
            anchor = find_anchor(
                nodes,
                individual.full_name or "",
                birth_date=individual.birth_date,
                age=individual.age,
            )
            if not anchor:
                # Track J: the graph node may carry a married/
                # maiden surname form as its label.
                for form in variant_name_forms_for(individual):
                    anchor = find_anchor(
                        nodes, form,
                        birth_date=individual.birth_date,
                        age=individual.age,
                    )
                    if anchor:
                        break
            if anchor:
                candidates = collect_photo_candidates(anchor["id"], nodes, edges)
            own_photo = getattr(individual, "photo_url", None)
            if own_photo and all(c["url"] != own_photo for c in candidates):
                candidates.append(
                    {"url": own_photo, "source": "subject", "node": individual.full_name}
                )
            analysis = analyze_photo_prerequisites(
                anchor, nodes, edges, candidates, individual
            )
            if not candidates:
                outcome = decide_photo_outcome(analysis, photos_found=0)
                if outcome is not None:
                    outcome["subject"] = individual.full_name
                    subject_outcomes.append(outcome)
                    Logger.info(
                        self.sketch_id,
                        {"message": (
                            f"[Photos] Incomplete for {individual.full_name}: "
                            f"{outcome['reason']}; run "
                            f"{', '.join(outcome['suggested_prerequisites']) or 'prerequisite enrichers'} first"
                        )},
                    )
                else:
                    Logger.info(
                        self.sketch_id,
                        {"message": f"[Photos] All applicable sources checked for {individual.full_name}; no photo exists yet"},
                    )
                enriched.append(individual)
                continue
            status, result = host_api_post(
                API_PATH,
                {"person_name": individual.full_name, "candidates": candidates},
                timeout=300,
            )
            if status != 200:
                error = str(result.get("error", status))
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Photos] collector failed for {individual.full_name}: {error}"},
                )
                outcome = decide_photo_outcome(
                    analysis, photos_found=0, collector_error=error
                )
                if outcome is not None:
                    outcome["subject"] = individual.full_name
                    subject_outcomes.append(outcome)
                enriched.append(individual)
                continue
            photos = result.get("photos") or []
            if photos:
                best = photos[0]
                try:
                    individual.photo_url = best["url"]
                    individual.photo_urls = json.dumps([p["url"] for p in photos])
                    individual.photo_count = len(photos)
                    individual.nodeImage = best["url"]
                except Exception:
                    pass
            else:
                outcome = decide_photo_outcome(analysis, photos_found=0)
                if outcome is not None:
                    outcome["subject"] = individual.full_name
                    subject_outcomes.append(outcome)
                    Logger.info(
                        self.sketch_id,
                        {"message": (
                            f"[Photos] Incomplete for {individual.full_name}: "
                            f"{outcome['reason']}"
                        )},
                    )
                else:
                    Logger.info(
                        self.sketch_id,
                        {"message": f"[Photos] All applicable sources checked for {individual.full_name}; no valid photo found"},
                    )
            self._extracted_data.append(
                {"individual": individual, "result": result, "candidates": candidates}
            )
            enriched.append(individual)
        if subject_outcomes:
            prerequisites: List[str] = []
            for outcome in subject_outcomes:
                for name in outcome.get("suggested_prerequisites") or []:
                    if name not in prerequisites:
                        prerequisites.append(name)
            names = ", ".join(
                str(o.get("subject") or "?") for o in subject_outcomes
            )
            checked_union: List[str] = []
            unchecked_union: List[str] = []
            for outcome in subject_outcomes:
                for name in outcome.get("sources_checked") or []:
                    if name not in checked_union:
                        checked_union.append(name)
                for name in outcome.get("sources_unchecked") or []:
                    if name not in unchecked_union:
                        unchecked_union.append(name)
            self._job_outcome = {
                "status": "incomplete",
                "reason": (
                    f"photo collection incomplete for {names}: "
                    "prerequisite enrichers should run first"
                ),
                "suggested_prerequisites": prerequisites,
                "sources_checked": checked_union,
                "sources_unchecked": unchecked_union,
                "subjects": subject_outcomes,
            }
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write the subject photo fields + one Image node per photo."""
        if not self._graph_service:
            return results
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            result = extraction["result"]
            photos = result.get("photos") or []
            duplicates = result.get("duplicates") or []
            self.create_node(stamp(individual, source=SOURCE))
            for photo in photos:
                dupes = [
                    d for d in duplicates
                    if d.get("duplicate_of")
                    and d.get("duplicate_of") == photo.get("phash")
                ]
                origin = str(photo.get("source") or SOURCE)
                exif = photo.get("exif")
                image = Image(
                    url=photo["url"],
                    source_url=photo["url"],
                    local_path=photo.get("file"),
                    phash=photo.get("phash"),
                    width=photo.get("width"),
                    height=photo.get("height"),
                    format=photo.get("format"),
                    file_size=photo.get("bytes"),
                    exif=json.dumps(exif) if exif else None,
                    source=origin,
                    duplicate_count=len(dupes) if dupes else None,
                    duplicate_urls=(
                        json.dumps([d["url"] for d in dupes if d.get("url")])
                        if dupes else None
                    ),
                    description=f"Photo of {individual.full_name}",
                )
                # Display image: the serializer lifts this extra to
                # the top-level GraphNode.nodeImage.
                image.nodeImage = photo["url"]
                # Stamp with the photo's origin so source/sources and
                # classification describe where the image came from;
                # the HAS_IMAGE edge carries collector provenance.
                self.create_node(stamp(image, source=origin))
                self.create_relationship(
                    individual, image, "HAS_IMAGE",
                    properties=provenance(SOURCE),
                )
            Logger.info(
                self.sketch_id,
                {"message": f"[Photos] {individual.full_name}: {len(photos)} unique, {len(duplicates)} duplicates, {len(result.get('failures') or [])} failed"},
            )
        return results
