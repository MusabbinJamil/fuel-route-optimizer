"""End-to-end API tests with OSRM and Nominatim replaced by fakes."""

from decimal import Decimal
from unittest import mock

import numpy as np
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from routeplanner.models import FuelStation, Place
from routeplanner.services import geo
from routeplanner.services.stations import reset_station_index

# A straight east-west road along latitude 40 from -100 to -80 (~1,060 mi).
ROUTE_POINTS = np.column_stack((np.full(201, 40.0), np.linspace(-100.0, -80.0, 201)))
ROUTE_MILES = float(geo.cumulative_miles(ROUTE_POINTS)[-1])


def osrm_payload(points=ROUTE_POINTS):
    return {
        "code": "Ok",
        "routes": [
            {
                "distance": float(geo.cumulative_miles(points)[-1]) * 1609.344,
                "duration": 16 * 3600.0,
                "geometry": geo.encode_polyline(points),
            }
        ],
    }


def fake_session(payload):
    response = mock.Mock(status_code=200)
    response.json.return_value = payload
    response.raise_for_status.return_value = None
    session = mock.Mock()
    session.get.return_value = response
    return session


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class RoutePlanApiTests(TestCase):
    url = reverse("route-plan")

    @classmethod
    def setUpTestData(cls):
        Place.objects.create(name="Startville", normalized_name="startville", state="KS", latitude=40.0, longitude=-100.0)
        Place.objects.create(name="Endburg", normalized_name="endburg", state="PA", latitude=40.0, longitude=-80.0)
        stations = [
            # (opis_id, longitude, price, latitude)
            (1, -99.95, "3.50", 40.0),
            (2, -97.00, "3.10", 40.0),
            (3, -95.00, "3.60", 40.0),
            (4, -92.00, "2.90", 40.02),
            (5, -88.00, "3.40", 40.0),
            (6, -85.00, "3.20", 40.0),
            (7, -90.00, "1.00", 41.5),  # cheap but ~100 miles off the road
        ]
        for opis_id, lon, price, lat in stations:
            FuelStation.objects.create(
                opis_id=opis_id, name=f"Station {opis_id}", address=f"I-70 Exit {opis_id}", city="Town",
                state="KS", retail_price=Decimal(price), latitude=lat, longitude=lon, geocode_source="gazetteer",
            )

    def setUp(self):
        cache.clear()
        reset_station_index()
        patcher = mock.patch("routeplanner.services.routing.session", return_value=fake_session(osrm_payload()))
        self.osrm = patcher.start()
        self.addCleanup(patcher.stop)

    def test_plans_the_cheapest_stops(self):
        response = self.client.get(self.url, {"start": "Startville, KS", "finish": "Endburg, PA"})
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()

        self.assertEqual(body["start"]["source"], "gazetteer")
        self.assertAlmostEqual(body["summary"]["distance_miles"], ROUTE_MILES, delta=0.1)
        self.assertAlmostEqual(body["summary"]["total_gallons"], ROUTE_MILES / 10, delta=0.02)
        stop_ids = [s["station_id"] for s in body["fuel_stops"]]
        self.assertNotIn(7, stop_ids)  # outside the corridor
        self.assertIn(4, stop_ids)  # the cheapest station on the road
        self.assertEqual(body["meta"]["external_api_calls"], {"routing": 1, "geocoding": 0})
        self.assertEqual(body["route"]["geometry"]["type"], "LineString")
        self.assertIn("/api/v1/route/map/?start=Startville", body["map_url"])

        costs = sum(s["cost"] for s in body["fuel_stops"]) + body["summary"]["starting_fuel"]["cost"]
        self.assertAlmostEqual(costs, body["summary"]["total_fuel_cost"], delta=0.05)

    def test_repeat_request_is_served_from_cache(self):
        params = {"start": "Startville, KS", "finish": "Endburg, PA"}
        self.client.get(self.url, params)
        body = self.client.get(self.url, params).json()
        self.assertTrue(body["meta"]["cached"])
        self.assertEqual(body["meta"]["external_api_calls"], {"routing": 0, "geocoding": 0})
        self.assertEqual(self.osrm.return_value.get.call_count, 1)

    def test_post_with_coordinates_and_without_geometry(self):
        response = self.client.post(
            self.url, {"start": "40.0,-100.0", "finish": "40.0,-80.0", "include_geometry": False}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["start"]["source"], "coordinates")
        self.assertNotIn("geometry", body["route"])

    def test_free_text_uses_nominatim_once_then_cache(self):
        nominatim = fake_session(
            [{"lat": "40.0", "lon": "-100.0", "display_name": "123 Main St, Startville, KS", "address": {"country_code": "us"}}]
        )
        with mock.patch("routeplanner.services.geocoding.session", return_value=nominatim):
            params = {"start": "123 Main St Startville", "finish": "Endburg, PA"}
            first = self.client.get(self.url, params).json()
            second = self.client.get(self.url, params).json()
        self.assertEqual(first["meta"]["external_api_calls"], {"routing": 1, "geocoding": 1})
        self.assertEqual(second["meta"]["external_api_calls"], {"routing": 0, "geocoding": 0})

    def test_candidates_on_request(self):
        body = self.client.get(
            self.url, {"start": "Startville, KS", "finish": "Endburg, PA", "include_candidates": "true"}
        ).json()
        self.assertEqual(len(body["candidate_stations"]), 6)

    def test_missing_parameters(self):
        response = self.client.get(self.url, {"start": "Startville, KS"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("finish", response.json()["error"]["fields"])

    def test_outside_usa(self):
        response = self.client.get(self.url, {"start": "51.5074,-0.1278", "finish": "Endburg, PA"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "outside_usa")

    def test_foreign_region_is_refused_without_a_call(self):
        nominatim = fake_session([])
        with mock.patch("routeplanner.services.geocoding.session", return_value=nominatim):
            response = self.client.get(self.url, {"start": "Toronto, ON", "finish": "Endburg, PA"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "outside_usa")
        nominatim.get.assert_not_called()

    def test_free_text_prefers_the_us_match(self):
        results = [
            {"lat": "48.2", "lon": "22.6", "display_name": "Svoboda, Ukraine", "address": {"country_code": "ua"}},
            {"lat": "40.0", "lon": "-100.0", "display_name": "Startville, Kansas", "address": {"country_code": "us"}},
        ]
        with mock.patch("routeplanner.services.geocoding.session", return_value=fake_session(results)):
            body = self.client.get(self.url, {"start": "Startville Kansas", "finish": "Endburg, PA"}).json()
        self.assertEqual(body["start"]["label"], "Startville, Kansas")

    def test_free_text_with_only_foreign_matches(self):
        paris = [{"lat": "48.85", "lon": "2.35", "display_name": "Paris, France", "address": {"country_code": "fr"}}]
        with mock.patch("routeplanner.services.geocoding.session", return_value=fake_session(paris)):
            response = self.client.get(self.url, {"start": "Eiffel Tower", "finish": "Endburg, PA"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "outside_usa")

    def test_unknown_place(self):
        with mock.patch("routeplanner.services.geocoding.session", return_value=fake_session([])):
            response = self.client.get(self.url, {"start": "Nowhere Special", "finish": "Endburg, PA"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "location_not_found")

    def test_no_route(self):
        self.osrm.return_value = fake_session({"code": "NoRoute", "message": "Impossible route"})
        response = self.client.get(self.url, {"start": "Startville, KS", "finish": "Endburg, PA"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "route_not_found")

    def test_gap_longer_than_range(self):
        FuelStation.objects.filter(opis_id__in=[3, 4, 5]).delete()  # leaves a ~650 mile gap
        reset_station_index()
        response = self.client.get(self.url, {"start": "Startville, KS", "finish": "Endburg, PA"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "no_fuel_plan")

    def test_map_page_reuses_the_cached_route(self):
        params = {"start": "Startville, KS", "finish": "Endburg, PA"}
        self.client.get(self.url, params)
        response = self.client.get(reverse("route-map"), params)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="plan-data"')
        self.assertContains(response, "Station 4")
        self.assertEqual(self.osrm.return_value.get.call_count, 1)
