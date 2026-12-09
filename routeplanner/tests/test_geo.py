import numpy as np
from django.test import SimpleTestCase

from routeplanner.services import geo
from routeplanner.services.places import gazetteer_names, normalize_place_name, split_city_state, state_code


class PolylineTests(SimpleTestCase):
    def test_decodes_the_reference_example(self):
        # From Google's polyline algorithm documentation (precision 5).
        points = geo.decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@", precision=5)
        np.testing.assert_allclose(points, [[38.5, -120.2], [40.7, -120.95], [43.252, -126.453]])

    def test_round_trip_at_precision_6(self):
        rng = np.random.default_rng(1)
        points = np.column_stack((rng.uniform(25, 49, 500), rng.uniform(-124, -67, 500))).round(6)
        np.testing.assert_allclose(geo.decode_polyline(geo.encode_polyline(points)), points, atol=1e-6)

    def test_empty(self):
        self.assertEqual(geo.decode_polyline("").shape, (0, 2))


class GeometryTests(SimpleTestCase):
    def test_haversine_new_york_to_los_angeles(self):
        self.assertAlmostEqual(float(geo.haversine_miles(40.7128, -74.0060, 34.0522, -118.2437)), 2445.6, delta=2)

    def test_resample_spacing_and_ends(self):
        points = np.array([[40.0, -100.0], [40.0, -99.9], [40.0, -99.0], [40.5, -99.0]])
        samples, along = geo.resample(points, 0.5)
        np.testing.assert_allclose(samples[[0, -1]], points[[0, -1]])
        self.assertAlmostEqual(along[-1], geo.cumulative_miles(points)[-1])
        np.testing.assert_allclose(np.diff(along)[:-1], 0.5)
        self.assertLessEqual(geo.segment_lengths(samples).max(), 0.5 + 1e-4)  # lat/lon interpolation vs great circle

    def test_simplify_drops_collinear_points(self):
        line = np.column_stack((np.full(100, 40.0), np.linspace(-100, -99, 100)))
        bent = np.vstack((line, [[40.5, -99.0]]))
        simplified = geo.simplify(bent, 0.1)
        np.testing.assert_allclose(simplified, [[40.0, -100.0], [40.0, -99.0], [40.5, -99.0]])

    def test_chord_conversion_round_trips(self):
        self.assertAlmostEqual(float(geo.chord_to_miles(geo.miles_to_chord(25.0))), 25.0, places=6)


class PlaceNameTests(SimpleTestCase):
    def test_gazetteer_suffixes_follow_the_lsad_code(self):
        self.assertEqual(gazetteer_names("Big Cabin town", "43"), ["Big Cabin"])
        self.assertEqual(gazetteer_names("Boise City city", "25"), ["Boise City"])
        self.assertEqual(gazetteer_names("Carson City", "00"), ["Carson City"])
        self.assertEqual(gazetteer_names("Indianapolis city (balance)", "00"), ["Indianapolis"])
        self.assertEqual(
            gazetteer_names("Athens-Clarke County unified government (balance)", "00"),
            ["Athens-Clarke County", "Athens"],
        )

    def test_normalisation(self):
        self.assertEqual(normalize_place_name("St. Louis"), normalize_place_name("Saint Louis"))
        self.assertEqual(normalize_place_name("DeForest"), normalize_place_name("De Forest"))
        self.assertEqual(normalize_place_name("Cañon City"), "canoncity")
        self.assertEqual(normalize_place_name("Ft. Worth"), normalize_place_name("Fort Worth"))

    def test_split_city_state(self):
        self.assertEqual(split_city_state("Dallas, TX"), ("Dallas", "TX"))
        self.assertEqual(split_city_state("dallas, texas, USA"), ("dallas", "TX"))
        self.assertIsNone(split_city_state("1600 Pennsylvania Ave NW, Washington, DC 20500"))
        self.assertIsNone(split_city_state("Toronto, ON"))
        self.assertEqual(state_code("Texas"), "TX")
