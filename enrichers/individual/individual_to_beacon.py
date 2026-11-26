"""Flowsint enricher: Beacon Schneider parcel search by owner name.

Input: an Individual node. Output: the parcel(s) they own as Location
nodes (with parcel_id, legal description, acreage, class, dwelling
details and assessed value as extra properties) plus the co-owner
Individual nodes.

Calls the Kali-local OSINT host API
(http://host.docker.internal:8000/trigger-beacon-name), which wraps
beacon.py (curl + session cookies from a real browser session).
"""

import re
import requests
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual, Location

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.common import formal_first_name, names_match, stamp

API_URL = "http://host.docker.internal:8000/trigger-beacon-name"
SUFFIXES = {"Jr", "Sr", "II", "III", "IV", "V"}


def parse_beacon_owner(owner_name: str) -> List[Dict[str, str]]:
    """Split a Beacon owner string into person name parts.

    Beacon renders owners as "LAST FIRST MIDDLE SUFFIX" and joins
    co-owners with " & ": "Conder Malcolm L Jr & Rhonda L". The second
    owner inherits the first owner's last name.
    """
    if not owner_name:
        return []
    parts = [p.strip() for p in owner_name.split("&")]
    people: List[Dict[str, str]] = []
    last_name = ""
    for part in parts:
        tokens = part.split()
        if not tokens:
            continue
        if len(people) == 0:
            # First owner carries the last name.
            last_name = tokens[0]
            first = tokens[1] if len(tokens) > 1 else ""
            rest = tokens[2:]
        else:
            first = tokens[0]
            rest = tokens[1:]
        suffix = ""
        if rest and rest[-1] in SUFFIXES:
            suffix = rest[-1]
            rest = rest[:-1]
        middle = " ".join(rest)
        full = f"{first} {middle} {last_name}".strip()
        if suffix:
            full = f"{full} {suffix}"
        people.append({
            "first": first,
            "middle": middle,
            "last": last_name,
            "suffix": suffix,
            "full": re.sub(r"\s+", " ", full).strip(),
        })
    return people


def parcel_to_location(parcel: Dict[str, Any]) -> Optional[Location]:
    """Build a Location node for a Beacon parcel (with extra properties)."""
    addr = parcel.get("address") or {}
    street = addr.get("street", "")
    city = addr.get("city", "")
    zip_code = addr.get("zip", "")
    if not street:
        return None
    dwelling = parcel.get("dwelling") or {}
    valuation = parcel.get("valuation") or {}
    total = valuation.get("total") or {}
    latest_year = max(total.keys()) if total else ""
    media = parcel.get("media") or {}
    media_files = parcel.get("media_files") or {}
    return Location(
        address=street,
        city=city,
        country="US",
        zip=zip_code,
        parcel_id=parcel.get("parcel_id", ""),
        tax_id=parcel.get("tax_id", ""),
        legal_description=parcel.get("legal_description", ""),
        acreage=parcel.get("legal_acres", ""),
        property_class=parcel.get("class", ""),
        taxing_district=parcel.get("taxing_district", ""),
        year_built=dwelling.get("year_built", ""),
        bed_rooms=dwelling.get("bed_rooms", ""),
        full_baths=dwelling.get("full_baths", ""),
        finished_area=dwelling.get("finished_area", ""),
        assessed_value=total.get(latest_year, "") if latest_year else "",
        assessed_year=latest_year,
        beacon_url=parcel.get("report_url", ""),
        photo_urls=media.get("photos", []),
        sketch_url=media.get("sketch", ""),
        photo_files=media_files.get("photos", []),
        sketch_file=media_files.get("sketch", ""),
    )


def parcel_media_documents(parcel: Dict[str, Any]) -> List[Tuple[Document, str]]:
    """Build a Document node for each parcel photo and for the sketch.

    Each photo/sketch gets its own node (linked to the Location with
    HAS_PHOTO / HAS_SKETCH) so Mat can review the images in the graph.
    The Document carries the local file path, the source URL, and the
    parcel ID. Returns [(Document, edge_type), ...].
    """
    docs: List[Tuple[Document, str]] = []
    media = parcel.get("media") or {}
    media_files = parcel.get("media_files") or {}
    parcel_id = parcel.get("parcel_id", "")
    addr = parcel.get("address") or {}
    street = addr.get("street", "") or parcel_id
    photos = media_files.get("photos") or []
    photo_urls = media.get("photos") or []
    for i, path in enumerate(photos):
        url = photo_urls[i] if i < len(photo_urls) else ""
        docs.append((
            stamp(Document(
                title=f"{street} — photo {i + 1}",
                doc_type="photo",
                file_path=str(path),
                source_url=url,
                parcel_id=parcel_id,
            )),
            "HAS_PHOTO",
        ))
    sketch_path = media_files.get("sketch") or ""
    if sketch_path:
        docs.append((
            stamp(Document(
                title=f"{street} — building sketch",
                doc_type="sketch",
                file_path=str(sketch_path),
                source_url=media.get("sketch", ""),
                parcel_id=parcel_id,
            )),
            "HAS_SKETCH",
        ))
    return docs


def owner_matches_seed(seed: Individual, found: Dict[str, str]) -> bool:
    """True if a parsed Beacon owner is the seed Individual.

    Matches on last name + first name, where the found first name may
    be the formal version of the seed's nickname (Jim -> James).
    """
    seed_first = (seed.first_name or "").strip()
    seed_last = (seed.last_name or "").strip()
    if not seed_first and seed.full_name:
        parts = seed.full_name.strip().split()
        if len(parts) >= 2:
            seed_first, seed_last = parts[0], parts[-1]
    found_first = (found.get("first") or "").strip()
    found_last = (found.get("last") or "").strip()
    if not seed_last or not found_last:
        return False
    if seed_last.lower() != found_last.lower():
        return False
    if not seed_first or not found_first:
        return True
    if seed_first.lower() == found_first.lower():
        return True
    # Found first name is the formal version of the seed's nickname.
    return formal_first_name(seed_first) == found_first


@flowsint_enricher
class IndividualToBeaconEnricher(Enricher):
    """[Beacon] Takes a person and finds parcels they own."""

    InputType = Individual
    OutputType = Location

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
        return "individual_to_beacon"

    @classmethod
    def category(cls) -> str:
        return "Individual"

    @classmethod
    def key(cls) -> str:
        return "full_name"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, str):
                cleaned.append(Individual.from_string(item.strip()))
            elif isinstance(item, dict) and item.get("full_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, Individual):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[Beacon] The input type did not match."},
            )
        return cleaned

    def _full_name(self, ind: Individual) -> str:
        """Best full name for the search (first + middle + last, or full_name)."""
        parts = [ind.first_name, ind.middle_name, ind.last_name]
        name = " ".join(p for p in parts if p).strip()
        if name:
            return name
        return (ind.full_name or "").strip()

    def __run_on_host(self, name: str) -> Optional[Dict[str, Any]]:
        Logger.info(
            self.sketch_id,
            {"message": f"[Beacon] Searching parcels owned by {name}..."},
        )
        try:
            response = requests.post(
                API_URL, json={"name": name}, timeout=300
            )
            if response.status_code == 200:
                data = response.json()
                if data.get("status") == "error":
                    Logger.error(
                        self.sketch_id,
                        {"message": f"[Beacon] API returned error: {data.get('error')}"},
                    )
                    return None
                return data
            Logger.error(
                self.sketch_id,
                {"message": f"[Beacon] API request failed with status {response.status_code}"},
            )
            return None
        except Exception as exc:  # noqa: BLE001 - log and continue
            Logger.error(
                self.sketch_id, {"message": f"[Beacon] Exception triggering API: {exc}"}
            )
            return None

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Search parcels by owner name."""
        enriched: List[OutputType] = []
        self._extracted_data = []

        for ind in data:
            name = self._full_name(ind)
            if not name:
                continue
            outcome = self.__run_on_host(name)
            if not outcome or outcome.get("status") != "success":
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Beacon] No parcels found for {name}"},
                )
                continue
            parcel = outcome.get("parcel", {})
            if not parcel:
                continue
            loc = parcel_to_location(parcel)
            if not loc:
                continue
            self._extracted_data.append(
                {"individual": ind, "location": loc, "parcel": parcel}
            )
            enriched.append(stamp(loc))

        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the parcel node, owner nodes, media nodes, and relationships."""
        if not self._graph_service:
            return results

        seen_people: Set[str] = set()

        for extraction in self._extracted_data:
            ind = extraction["individual"]
            loc = extraction["location"]
            parcel = extraction["parcel"]

            owner_name = (parcel.get("owner") or {}).get("name", "")
            owners = parse_beacon_owner(owner_name)

            # Name-variant update FIRST: if a parsed owner IS the seed
            # Individual (possibly under a formal name — Jim vs James),
            # update the seed node to the formal name and keep the seed
            # name as an alias, so no duplicate node is created.
            for person in owners:
                if owner_matches_seed(ind, person):
                    seed_name = (ind.full_name or "").strip()
                    full = person["full"]
                    if seed_name and not names_match(full, seed_name):
                        if ind.aliases is None:
                            ind.aliases = []
                        if seed_name not in ind.aliases:
                            ind.aliases.append(seed_name)
                        ind.full_name = full
                        ind.first_name = person["first"]
                        ind.middle_name = person["middle"]
                        ind.last_name = person["last"]
                    break

            self.create_node(stamp(ind))
            self.create_node(stamp(loc))
            self.create_relationship(ind, loc, "OWNS")

            # Photo + sketch Document nodes for review.
            for doc, edge in parcel_media_documents(parcel):
                self.create_node(doc)
                self.create_relationship(loc, doc, edge)

            for person in owners:
                full = person["full"]
                if not full or full in seen_people:
                    continue
                seen_people.add(full)
                if owner_matches_seed(ind, person):
                    # Already the seed node (updated above); link it.
                    owner_ind = ind
                else:
                    owner_ind = Individual(
                        first_name=person["first"],
                        middle_name=person["middle"],
                        last_name=person["last"],
                        full_name=full,
                    )
                    self.create_node(stamp(owner_ind))
                self.create_relationship(owner_ind, loc, "OWNS")
                # If the owner's mailing address is the parcel, they live there.
                mailing = (parcel.get("owner") or {}).get("mailing_address", "")
                addr = parcel.get("address") or {}
                if mailing and addr.get("street") and addr["street"].lower() in mailing.lower():
                    self.create_relationship(owner_ind, loc, "LIVES_AT")

        return results
