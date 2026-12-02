"""Tests for geocoding, the geocode/imagery enrichers, empty-input hardening.

Covers:
- Census + Nominatim response parsing (fixtures pinned to the
  real provider shapes, incl. the live 403 W Logan St Census
  response) and precision mapping.
- Address vagueness / US-detection / provider routing.
- location_to_geocode enricher: writes lat/lon + provenance,
  skips already-geocoded locations, closes INCOMPLETE on a
  vague address.
- location_to_imagery enricher: auto-geocodes, builds Image
  nodes + HAS_IMAGE from a mocked host capture, records Street
  View capture date, closes INCOMPLETE only when zero images.
- Empty-primary hardening: a Username node with no value ends
  INCOMPLETE with the reason instead of silently succeeding;
  mixed inputs still run the usable ones.
- Media URL signing parity between the imagery enricher and
  the API media route.

Run: python -m pytest tests/test_geocoding.py -q
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent))

import enricher_harness as harness  # noqa: E402

HANDLES = harness.install_stubs()
T = HANDLES["types"]
geocoding = HANDLES["geocoding"]

# Real Census response shape for 403 W Logan St, Brazil, IN
# (captured live 2026-12-02).
CENSUS_LOGAN = {
    "result": {
        "input": {"address": {"address": "403 W Logan St, Brazil, IN 47834"}},
        "addressMatches": [
            {
                "tigerLine": {"side": "R", "tigerLineId": "657898285"},
                "coordinates": {"x": -87.13200431176, "y": 39.528076617292},
                "addressComponents": {
                    "zip": "47834", "streetName": "LOGAN", "preType": "",
                    "city": "BRAZIL", "preDirection": "W",
                    "suffixDirection": "", "fromAddress": "401",
                    "state": "IN", "suffixType": "ST", "toAddress": "499",
                    "suffixQualifier": "", "preQualifier": "",
                },
                "matchedAddress": "403 W LOGAN ST, BRAZIL, IN, 47834",
            }
        ],
    }
}

CENSUS_NO_MATCH = {"result": {"input": {}, "addressMatches": []}}

NOMINATIM_BUILDING = [
    {
        "lat": "39.5281000", "lon": "-87.1320000",
        "class": "building", "type": "yes", "addresstype": "building",
        "display_name": "403, West Logan Street, Brazil, Clay County, Indiana, 47834, United States",
        "address": {
            "house_number": "403", "road": "West Logan Street",
            "city": "Brazil", "state": "Indiana", "postcode": "47834",
        },
    }
]

NOMINATIM_CITY = [
    {
        "lat": "39.5237", "lon": "-87.1250",
        "class": "place", "type": "city", "addresstype": "city",
        "display_name": "Brazil, Clay County, Indiana, United States",
        "address": {"city": "Brazil", "state": "Indiana"},
    }
]

NOMINATIM_POSTCODE = [
    {
        "lat": "39.5300", "lon": "-87.1300",
        "class": "place", "type": "postcode", "addresstype": "postcode",
        "display_name": "47834, Brazil, Indiana, United States",
        "address": {"postcode": "47834", "city": "Brazil"},
    }
]


class CensusParsingTests(unittest.TestCase):
    def test_logan_street_match(self) -> None:
        result = geocoding.parse_census_response(CENSUS_LOGAN)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertAlmostEqual(result["latitude"], 39.528076617292)
        self.assertAlmostEqual(result["longitude"], -87.13200431176)
        self.assertEqual(result["precision"], "interpolated")
        self.assertEqual(result["source"], "us_census")
        self.assertEqual(
            result["matched_address"], "403 W LOGAN ST, BRAZIL, IN, 47834"
        )
        self.assertEqual(result["components"]["city"], "Brazil")
        self.assertEqual(result["components"]["state"], "IN")
        self.assertEqual(result["components"]["zip"], "47834")

    def test_no_match_returns_none(self) -> None:
        self.assertIsNone(geocoding.parse_census_response(CENSUS_NO_MATCH))
        self.assertIsNone(geocoding.parse_census_response({}))
        self.assertIsNone(geocoding.parse_census_response(None))
        self.assertIsNone(geocoding.parse_census_response({"result": {}}))

    def test_bad_coordinates_return_none(self) -> None:
        payload = {"result": {"addressMatches": [{"coordinates": {"x": "east"}}]}}
        self.assertIsNone(geocoding.parse_census_response(payload))


class NominatimParsingTests(unittest.TestCase):
    def test_building_is_rooftop(self) -> None:
        result = geocoding.parse_nominatim_response(NOMINATIM_BUILDING)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result["precision"], "rooftop")
        self.assertEqual(result["source"], "nominatim")
        self.assertAlmostEqual(result["latitude"], 39.5281)
        self.assertEqual(result["components"]["zip"], "47834")

    def test_city_and_postcode_precision(self) -> None:
        city = geocoding.parse_nominatim_response(NOMINATIM_CITY)
        assert city is not None
        self.assertEqual(city["precision"], "city")
        postcode = geocoding.parse_nominatim_response(NOMINATIM_POSTCODE)
        assert postcode is not None
        self.assertEqual(postcode["precision"], "zip")

    def test_empty_and_invalid(self) -> None:
        self.assertIsNone(geocoding.parse_nominatim_response([]))
        self.assertIsNone(geocoding.parse_nominatim_response(None))
        self.assertIsNone(geocoding.parse_nominatim_response([{"lat": "x"}]))


class AddressLogicTests(unittest.TestCase):
    def test_build_query(self) -> None:
        self.assertEqual(
            geocoding.build_address_query(
                "403 W Logan St", "Brazil", "IN", "47834", "US"
            ),
            "403 W Logan St, Brazil, IN 47834, US",
        )
        self.assertEqual(
            geocoding.build_address_query("1 Main St", "", "", "", ""),
            "1 Main St",
        )

    def test_us_detection(self) -> None:
        self.assertTrue(geocoding.is_us_address("IN", "47834", "US"))
        self.assertTrue(geocoding.is_us_address("", "47834", ""))
        self.assertTrue(geocoding.is_us_address("IN", "", ""))
        self.assertFalse(geocoding.is_us_address("", "", "Canada"))
        self.assertFalse(geocoding.is_us_address("ON", "M4B 1B3", "Canada"))
        self.assertFalse(geocoding.is_us_address("", "", ""))

    def test_vagueness(self) -> None:
        self.assertTrue(geocoding.address_too_vague(""))
        self.assertTrue(geocoding.address_too_vague(None))
        self.assertTrue(geocoding.address_too_vague("Brazil"))
        self.assertTrue(geocoding.address_too_vague("near the river"))
        self.assertFalse(geocoding.address_too_vague("403 W Logan St"))
        self.assertFalse(geocoding.address_too_vague("W Logan St"))
        self.assertFalse(geocoding.address_too_vague("County Road 1000 N"))


class GeocodeRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_census = geocoding.fetch_census
        self._orig_nominatim = geocoding.fetch_nominatim
        self.calls: List[str] = []

    def tearDown(self) -> None:
        geocoding.fetch_census = self._orig_census
        geocoding.fetch_nominatim = self._orig_nominatim

    def test_us_address_census_first(self) -> None:
        geocoding.fetch_census = lambda q: (
            self.calls.append("census"),
            geocoding.parse_census_response(CENSUS_LOGAN),
        )[1]
        geocoding.fetch_nominatim = lambda q: (
            self.calls.append("nominatim"), None
        )[1]
        result, reason = geocoding.geocode_address(
            "403 W Logan St", "Brazil", "IN", "47834", "US"
        )
        self.assertIsNone(reason)
        assert result is not None
        self.assertEqual(result["source"], "us_census")
        self.assertEqual(self.calls, ["census"])

    def test_census_miss_falls_back_to_nominatim(self) -> None:
        geocoding.fetch_census = lambda q: None
        geocoding.fetch_nominatim = lambda q: (
            geocoding.parse_nominatim_response(NOMINATIM_BUILDING)
        )
        result, reason = geocoding.geocode_address(
            "403 W Logan St", "Brazil", "IN", "47834", "US"
        )
        self.assertIsNone(reason)
        assert result is not None
        self.assertEqual(result["source"], "nominatim")

    def test_non_us_skips_census(self) -> None:
        geocoding.fetch_census = lambda q: self.fail("census called")
        geocoding.fetch_nominatim = lambda q: (
            geocoding.parse_nominatim_response(NOMINATIM_BUILDING)
        )
        result, _ = geocoding.geocode_address(
            "1 Main St", "Toronto", "ON", "M4B 1B3", "Canada"
        )
        assert result is not None
        self.assertEqual(result["source"], "nominatim")

    def test_vague_address_refused_without_fetch(self) -> None:
        geocoding.fetch_census = lambda q: self.fail("census called")
        geocoding.fetch_nominatim = lambda q: self.fail("nominatim called")
        result, reason = geocoding.geocode_address("Brazil", "", "", "", "")
        self.assertIsNone(result)
        self.assertIn("too vague", reason or "")

    def test_no_match_reason(self) -> None:
        geocoding.fetch_census = lambda q: None
        geocoding.fetch_nominatim = lambda q: None
        result, reason = geocoding.geocode_address(
            "99999 Nowhere Rd", "Brazil", "IN", "47834", "US"
        )
        self.assertIsNone(result)
        self.assertIn("no geocode match", reason or "")


def make_location(**overrides: Any) -> Any:
    """Build a stub Location with Labaume-address defaults."""
    fields = {
        "address": "403 W Logan St", "city": "Brazil", "state": "IN",
        "zip": "47834", "country": "US",
    }
    fields.update(overrides)
    loc = T["Location"](**fields)
    loc.nodeLabel = f"{fields['address']}, {fields['city']}, US"
    return loc


class GeocodeEnricherTests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_census = geocoding.fetch_census
        self._orig_nominatim = geocoding.fetch_nominatim
        geocoding.fetch_census = lambda q: (
            geocoding.parse_census_response(CENSUS_LOGAN)
        )
        geocoding.fetch_nominatim = lambda q: None

    def tearDown(self) -> None:
        geocoding.fetch_census = self._orig_census
        geocoding.fetch_nominatim = self._orig_nominatim

    def _run(self, inputs: List[Any]) -> Any:
        cls = harness.load_enricher("enrichers/location/location_to_geocode.py")
        enricher = cls()
        enricher._results = asyncio.run(enricher.execute(list(inputs)))
        return enricher

    def test_writes_coordinates_and_provenance(self) -> None:
        loc = make_location()
        enricher = self._run([loc])
        self.assertIsNone(enricher._job_outcome)
        self.assertEqual(len(enricher._results), 1)
        self.assertAlmostEqual(loc.latitude, 39.528076617292)
        self.assertAlmostEqual(loc.longitude, -87.13200431176)
        self.assertEqual(loc.geocode_source, "us_census")
        self.assertEqual(loc.geocode_precision, "interpolated")
        self.assertTrue(getattr(loc, "collected_at", None))
        self.assertIn(loc, enricher.created_nodes)

    def test_skips_already_geocoded(self) -> None:
        loc = make_location(latitude=39.5, longitude=-87.1)
        enricher = self._run([loc])
        self.assertIsNone(enricher._job_outcome)
        self.assertEqual(enricher._results, [])
        self.assertEqual(enricher.created_nodes, [])

    def test_vague_address_closes_incomplete(self) -> None:
        loc = make_location(address="Brazil")
        enricher = self._run([loc])
        outcome = enricher._job_outcome
        self.assertIsNotNone(outcome)
        assert outcome is not None
        self.assertEqual(outcome["status"], "incomplete")
        self.assertIn("too vague", outcome["reason"])
        self.assertEqual(enricher._results, [])

    def test_fills_missing_zip_and_state(self) -> None:
        loc = make_location(zip="", state="")
        self._run([loc])
        self.assertEqual(loc.zip, "47834")
        self.assertEqual(loc.state, "IN")


IMAGERY_HOST_RESPONSE: Dict[str, Any] = {
    "status": "success",
    "streetview_available": True,
    "images": [
        {
            "kind": "satellite", "source": "google_maps",
            "filename": "satellite-abcdef012345.png",
            "file": "/data/imagery/s/l/satellite-abcdef012345.png",
            "maps_url": "https://www.google.com/maps/@39.528,-87.132,19z/data=!3m1!1e3",
            "width": 1280, "height": 960, "bytes": 410000,
            "phash": "abcdef0123456789", "zoom": 19,
        },
        {
            "kind": "map", "source": "google_maps",
            "filename": "map-abcdef012346.png",
            "file": "/data/imagery/s/l/map-abcdef012346.png",
            "maps_url": "https://www.google.com/maps/@39.528,-87.132,19z",
            "width": 1280, "height": 960, "bytes": 220000,
            "phash": "abcdef0123456790", "zoom": 19,
        },
        {
            "kind": "streetview", "source": "google_maps",
            "filename": "streetview-abcdef012347.png",
            "file": "/data/imagery/s/l/streetview-abcdef012347.png",
            "maps_url": "https://www.google.com/maps/@?api=1&map_action=pano&pano=X&heading=180.0",
            "width": 1280, "height": 960, "bytes": 380000,
            "phash": "abcdef0123456791", "zoom": 19,
            "capture_date": "May 2024", "pano_id": "X",
            "heading": 180.0, "pano_distance_m": 12.5,
        },
    ],
    "failures": [],
}


class _FakeResponse:
    def __init__(self, status: int, payload: Dict[str, Any]) -> None:
        self.status_code = status
        self._payload = payload
        self.text = ""

    def json(self) -> Dict[str, Any]:
        return self._payload


class ImageryEnricherTests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_census = geocoding.fetch_census
        self._orig_nominatim = geocoding.fetch_nominatim
        geocoding.fetch_census = lambda q: (
            geocoding.parse_census_response(CENSUS_LOGAN)
        )
        geocoding.fetch_nominatim = lambda q: None
        self._orig_post = HANDLES["host_api_client"].post
        self.host_calls: List[Dict[str, Any]] = []

        def fake_post(url: str, json: Any = None, timeout: int = 300, **_kw: Any) -> Any:
            self.host_calls.append(json or {})
            return _FakeResponse(200, IMAGERY_HOST_RESPONSE)

        HANDLES["host_api_client"].post = fake_post
        os.environ["AUTH_SECRET"] = "test-secret"

    def tearDown(self) -> None:
        geocoding.fetch_census = self._orig_census
        geocoding.fetch_nominatim = self._orig_nominatim
        HANDLES["host_api_client"].post = self._orig_post

    def _run(self, inputs: List[Any]) -> Any:
        cls = harness.load_enricher("enrichers/location/location_to_imagery.py")
        enricher = cls()
        enricher._results = asyncio.run(enricher.execute(list(inputs)))
        return enricher

    def test_auto_geocodes_and_builds_images(self) -> None:
        loc = make_location()
        enricher = self._run([loc])
        self.assertIsNone(enricher._job_outcome)
        # Auto-geocode wrote coordinates before the host call.
        self.assertAlmostEqual(loc.latitude, 39.528076617292)
        self.assertEqual(len(self.host_calls), 1)
        self.assertAlmostEqual(self.host_calls[0]["lat"], 39.528076617292)
        images = [n for n in enricher.created_nodes
                  if type(n).__name__ == "Image"]
        self.assertEqual(len(images), 3)
        kinds = {img.imagery_kind for img in images}
        self.assertEqual(kinds, {"satellite", "map", "streetview"})
        streetview = next(i for i in images if i.imagery_kind == "streetview")
        self.assertEqual(streetview.capture_date, "May 2024")
        self.assertEqual(streetview.pano_distance_m, 12.5)
        for img in images:
            self.assertTrue(getattr(img, "collected_at", None))
            self.assertIn("/api/media/imagery/", img.url)
            self.assertIn("sig=", img.url)
        has_image = [
            r for r in enricher.created_relationships
            if r["label"] == "HAS_IMAGE"
        ]
        self.assertEqual(len(has_image), 3)
        # Location thumbnail points at the satellite capture.
        satellite = next(i for i in images if i.imagery_kind == "satellite")
        self.assertEqual(loc.nodeImage, satellite.url)
        self.assertTrue(loc.streetview_available)

    def test_zero_images_closes_incomplete(self) -> None:
        def empty_post(url: str, json: Any = None, timeout: int = 300, **_kw: Any) -> Any:
            return _FakeResponse(200, {
                "status": "error", "images": [],
                "failures": [{"kind": "satellite", "error": "blank"}],
                "error": "capture failed",
            })

        HANDLES["host_api_client"].post = empty_post
        enricher = self._run([make_location()])
        outcome = enricher._job_outcome
        self.assertIsNotNone(outcome)
        assert outcome is not None
        self.assertEqual(outcome["status"], "incomplete")

    def test_media_signature_matches_spec(self) -> None:
        cls = harness.load_enricher("enrichers/location/location_to_imagery.py")
        module = sys.modules[cls.__module__]
        sig = module.media_signature("sk-1", "loc-2", "satellite-abcdef012345.png")
        expected = hmac.new(
            b"test-secret",
            b"imagery/sk-1/loc-2/satellite-abcdef012345.png",
            hashlib.sha256,
        ).hexdigest()[:32]
        self.assertEqual(sig, expected)
        url = module.media_url("sk-1", "loc-2", "satellite-abcdef012345.png")
        self.assertTrue(url.endswith(f"?sig={expected}"))
        self.assertIn("/api/media/imagery/sk-1/loc-2/", url)


class EmptyInputHardeningTests(unittest.TestCase):
    """The 2026-12-02 silent-success bug: empty primary values."""

    def test_sherlock_empty_username_closes_incomplete(self) -> None:
        cls = harness.load_enricher("enrichers/username/username_to_sherlock.py")
        enricher = cls()
        results = asyncio.run(
            enricher.execute([T["Username"](value="")])
        )
        self.assertEqual(results, [])
        outcome = enricher._job_outcome
        self.assertIsNotNone(outcome)
        assert outcome is not None
        self.assertEqual(outcome["status"], "incomplete")
        self.assertIn("empty primary", outcome["reason"])
        self.assertEqual(enricher.created_nodes, [])

    def test_sherlock_whitespace_username_closes_incomplete(self) -> None:
        cls = harness.load_enricher("enrichers/username/username_to_sherlock.py")
        enricher = cls()
        asyncio.run(enricher.execute([T["Username"](value="   ")]))
        self.assertIsNotNone(enricher._job_outcome)

    def test_mixed_inputs_run_the_usable_one(self) -> None:
        cls = harness.load_enricher("enrichers/username/username_to_sherlock.py")
        calls: List[Dict[str, Any]] = []

        def fake_post(url: str, json: Any = None, timeout: int = 300, **_kw: Any) -> Any:
            calls.append(json or {})
            return _FakeResponse(200, {"found": [
                {"url": "https://github.com/janeq", "site": "GitHub"},
            ]})

        original = HANDLES["host_api_client"].post
        HANDLES["host_api_client"].post = fake_post
        try:
            enricher = cls()
            results = asyncio.run(enricher.execute([
                T["Username"](value=""),
                T["Username"](value="janeq"),
            ]))
        finally:
            HANDLES["host_api_client"].post = original
        self.assertIsNone(enricher._job_outcome)
        self.assertEqual(len(results), 1)
        self.assertEqual([c.get("username") for c in calls], ["janeq"])

    def test_geocode_empty_address_closes_incomplete(self) -> None:
        cls = harness.load_enricher("enrichers/location/location_to_geocode.py")
        enricher = cls()
        asyncio.run(enricher.execute([
            T["Location"](address="", city="", state="", zip="", country="US")
        ]))
        outcome = enricher._job_outcome
        self.assertIsNotNone(outcome)
        assert outcome is not None
        self.assertEqual(outcome["status"], "incomplete")

    def test_no_inputs_closes_incomplete(self) -> None:
        cls = harness.load_enricher("enrichers/username/username_to_sherlock.py")
        enricher = cls()
        asyncio.run(enricher.execute([]))
        outcome = enricher._job_outcome
        self.assertIsNotNone(outcome)
        assert outcome is not None
        self.assertIn("no input nodes", outcome["reason"])


if __name__ == "__main__":
    unittest.main()
