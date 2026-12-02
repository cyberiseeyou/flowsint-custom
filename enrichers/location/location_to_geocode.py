"""Flowsint enricher: geocode a Location to latitude/longitude.

Input: a Location node. Output: the same Location with
latitude/longitude written (plus geocode_source,
geocode_precision, and geocode_matched_address provenance).

Resolution is container-side against two free, keyless APIs —
the US Census geocoder first for US addresses, Nominatim
(OpenStreetMap) as fallback / for non-US addresses. See
``flowsint_enrichers.geocoding`` for precision semantics.
Coordinates land in the Location type's latitude/longitude
fields, which is exactly what the sketch map panel reads.

Addresses too vague for street-level placement (no street
address) end the job INCOMPLETE with the reason instead of
silently pinning a city centroid. Locations that already carry
coordinates are skipped unless ``force`` is set.
"""

from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Location

from flowsint_enrichers.geocoding import geocode_address
from flowsint_enrichers.osint_common import stamp
from flowsint_enrichers.registry import flowsint_enricher

SOURCE_BY_PROVIDER = {
    "us_census": "us_census_geocoder",
    "nominatim": "nominatim",
}


def _truthy(value: Any) -> bool:
    """Parse a params-schema string flag ("true"/"1"/"yes")."""
    return str(value or "").strip().lower() in {"true", "1", "yes"}


@flowsint_enricher
class LocationToGeocodeEnricher(Enricher):
    """[Geocode] Adds latitude/longitude to an address."""

    InputType = Location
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
        return [
            {
                "name": "force",
                "type": "string",
                "default": "false",
                "description": (
                    "Re-geocode even when coordinates already exist "
                    "(\"true\"/\"false\")."
                ),
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "location_to_geocode"

    @classmethod
    def category(cls) -> str:
        return "Location"

    @classmethod
    def key(cls) -> str:
        return "address"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, str):
                cleaned.append(Location(
                    address=item.strip(), city="", state="",
                    zip="", country="US",
                ))
            elif isinstance(item, dict) and item.get("address"):
                cleaned.append(Location(
                    **{"city": "", "state": "", "zip": "", "country": "US",
                       **item}
                ))
            elif isinstance(item, Location):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[Geocode] The input type did not match."},
            )
        return cleaned

    @staticmethod
    def _has_coordinates(loc: Location) -> bool:
        """True when the Location already carries lat/lon."""
        return (
            getattr(loc, "latitude", None) is not None
            and getattr(loc, "longitude", None) is not None
        )

    @staticmethod
    def apply_geocode(loc: Location, result: Dict[str, Any]) -> Location:
        """Write a geocode result onto a Location, in place.

        Only coordinates and provenance extras change: address,
        city, and country feed the node label, so touching them
        would fork the node instead of updating it. A missing ZIP
        or state is filled from the matched components (neither
        is in the label).

        Args:
            loc: Location to update.
            result: Geocode result from ``geocode_address``.

        Returns:
            The same Location, stamped with provider provenance.
        """
        loc.latitude = result["latitude"]
        loc.longitude = result["longitude"]
        loc.geocode_source = result["source"]
        loc.geocode_precision = result["precision"]
        loc.geocode_matched_address = result.get("matched_address") or ""
        components = result.get("components") or {}
        if not (loc.zip or "").strip() and components.get("zip"):
            loc.zip = components["zip"]
        if not str(getattr(loc, "state", "") or "").strip() \
                and components.get("state"):
            loc.state = components["state"]
        return stamp(
            loc, source=SOURCE_BY_PROVIDER.get(result["source"], result["source"])
        )

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Geocode each Location that lacks coordinates."""
        force = _truthy(self.params.get("force"))
        enriched: List[OutputType] = []
        self._extracted_data = []
        failures: List[str] = []

        for loc in data:
            label = loc.nodeLabel or loc.address or "location"
            if self._has_coordinates(loc) and not force:
                Logger.info(
                    self.sketch_id,
                    {"message": (
                        f"[Geocode] {label} already has coordinates "
                        f"({loc.latitude}, {loc.longitude}); skipping"
                    )},
                )
                continue
            result, reason = geocode_address(
                loc.address,
                city=loc.city,
                state=getattr(loc, "state", ""),
                zip_code=loc.zip,
                country=loc.country,
            )
            if result is None:
                failures.append(f"{label}: {reason}")
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Geocode] No coordinates for {label}: {reason}"},
                )
                continue
            self.apply_geocode(loc, result)
            Logger.info(
                self.sketch_id,
                {"message": (
                    f"[Geocode] {label} -> ({result['latitude']:.6f}, "
                    f"{result['longitude']:.6f}) via {result['source']} "
                    f"({result['precision']})"
                )},
            )
            self._extracted_data.append(loc)
            enriched.append(loc)

        if failures:
            self._job_outcome = {
                "status": "incomplete",
                "reason": "geocoding incomplete: " + "; ".join(failures),
                "sources_checked": ["us_census", "nominatim"],
                "sources_unchecked": [],
                "suggested_prerequisites": [],
            }
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write coordinates back onto the Location nodes.

        The mutated input objects carry every original property,
        so the label-keyed merge updates the existing node in
        place instead of forking a duplicate.
        """
        if not self._graph_service:
            return results
        for loc in self._extracted_data:
            self.create_node(loc)
        return results
