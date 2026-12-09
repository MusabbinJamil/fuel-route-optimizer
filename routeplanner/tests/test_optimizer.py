import random

import numpy as np
from django.test import SimpleTestCase

from routeplanner.services.optimizer import InfeasibleRouteError, optimise, plan_fuel_stops


def brute_force_cost(positions, prices, route_miles, range_miles, stop_penalty=0.0):
    """Exact minimum of purchase cost + stop_penalty per stop, one fuel unit at a time.

    Same rules as the planner: arrive at the first station with an empty
    tank, the tank holds ``range_miles``, mpg = 1. Returns None when the
    trip is impossible.
    """
    order = sorted(range(len(positions)), key=lambda i: (positions[i], prices[i]))
    pos = [positions[i] for i in order]
    price = [prices[i] for i in order]
    if not pos or pos[0] > range_miles:
        return None
    inf = float("inf")
    dp = [0.0] + [inf] * range_miles  # dp[f]: cheapest cost to be here with f fuel
    for k in range(len(pos)):
        bought = dp[:]
        chain = inf  # cheapest way to leave with g units having bought at least one here
        for g in range(1, range_miles + 1):
            chain = min(chain, dp[g - 1]) + price[k]
            bought[g] = min(dp[g], chain + stop_penalty)
        nxt = pos[k + 1] if k + 1 < len(pos) else route_miles
        d = nxt - pos[k]
        dp = [bought[f + d] if f + d <= range_miles else inf for f in range(range_miles + 1)]
    best = min(dp)
    return None if best == inf else best


class GreedyPlannerTests(SimpleTestCase):
    def plan(self, positions, prices, route, range_miles=500, mpg=10):
        return plan_fuel_stops(np.array(positions, float), np.array(prices, float), route, range_miles=range_miles, mpg=mpg)

    def test_short_trip_buys_only_what_it_needs(self):
        plan = self.plan([0], [3.0], 300)
        self.assertEqual(len(plan.purchases), 1)
        self.assertAlmostEqual(plan.purchases[0].gallons, 30)
        self.assertAlmostEqual(plan.total_cost, 90)

    def test_buys_just_enough_to_reach_a_cheaper_station(self):
        plan = self.plan([0, 100], [4.0, 3.0], 400)
        first, second = plan.purchases
        self.assertAlmostEqual(first.gallons, 10)  # 100 miles to the cheaper station
        self.assertAlmostEqual(second.gallons, 30)  # the remaining 300 miles at $3
        self.assertAlmostEqual(plan.total_cost, 10 * 4 + 30 * 3)

    def test_fills_up_when_the_next_station_is_dearer(self):
        # From $3 at mile 0, nothing cheaper is in range: fill up (50 gal),
        # drive to the cheapest reachable station, then top up to finish.
        plan = self.plan([0, 300, 450], [3.0, 3.5, 3.2], 800)
        self.assertEqual([p.position_miles for p in plan.purchases], [0, 450])
        self.assertAlmostEqual(plan.purchases[0].gallons, 50)
        self.assertAlmostEqual(plan.purchases[1].gallons, 30)  # 350 miles left, 5 gal in the tank on arrival
        self.assertAlmostEqual(plan.purchases[1].fuel_on_arrival_gallons, 5)

    def test_every_mile_is_paid_for(self):
        plan = self.plan([12, 300, 610, 900], [3.1, 3.4, 2.9, 3.6], 1200)
        self.assertAlmostEqual(plan.total_gallons, 120)
        self.assertAlmostEqual(plan.starting_fuel_gallons, 1.2)
        self.assertAlmostEqual(plan.starting_fuel_price, 3.1)

    def test_gap_longer_than_range_is_reported(self):
        with self.assertRaises(InfeasibleRouteError) as ctx:
            self.plan([0, 100, 700], [3.0, 3.0, 3.0], 900)
        self.assertEqual((ctx.exception.gap_start_miles, ctx.exception.gap_end_miles), (100, 700))

    def test_no_stations(self):
        with self.assertRaises(InfeasibleRouteError):
            self.plan([], [], 100)

    def test_co_located_stations_use_the_cheapest(self):
        plan = self.plan([50, 50, 50], [3.5, 3.1, 3.3], 400)
        self.assertEqual(len(plan.purchases), 1)
        self.assertAlmostEqual(plan.purchases[0].price, 3.1)

    def test_tank_never_exceeds_capacity_or_goes_negative(self):
        rng = random.Random(7)
        positions = sorted(rng.uniform(0, 3000) for _ in range(300))
        prices = [rng.uniform(2.8, 4.2) for _ in positions]
        plan = self.plan(positions, prices, 3000)
        for p in plan.purchases:
            self.assertGreaterEqual(p.fuel_on_arrival_gallons, -1e-9)
            self.assertLessEqual(p.fuel_on_departure_gallons, 50 + 1e-9)

    def test_matches_exhaustive_search_on_random_trips(self):
        rng = random.Random(42)
        for _ in range(400):
            range_miles = rng.randint(5, 40)
            route = rng.randint(1, 160)
            n = rng.randint(1, 14)
            positions = [rng.randint(0, route) for _ in range(n)]
            prices = [rng.randint(1, 9) for _ in range(n)]
            expected = brute_force_cost(positions, prices, route, range_miles)
            if expected is None:
                with self.assertRaises(InfeasibleRouteError):
                    self.plan(positions, prices, route, range_miles=range_miles, mpg=1)
            else:
                plan = self.plan(positions, prices, route, range_miles=range_miles, mpg=1)
                purchased = sum(p.cost for p in plan.purchases)
                self.assertAlmostEqual(purchased, expected, places=6, msg=(positions, prices, route, range_miles))


class StopSelectionTests(SimpleTestCase):
    def test_matches_exhaustive_search_with_a_stop_cost(self):
        rng = random.Random(3)
        checked = 0
        for _ in range(400):
            range_miles = rng.randint(5, 40)
            route = rng.randint(1, 160)
            n = rng.randint(1, 14)
            positions = [rng.randint(0, route) for _ in range(n)]
            prices = [rng.randint(1, 9) for _ in range(n)]
            penalty = rng.choice([0.5, 3.0, 12.0])
            expected = brute_force_cost(positions, prices, route, range_miles, penalty)
            if expected is None:
                continue
            plan = optimise(
                positions, prices, route, range_miles=range_miles, mpg=1, stop_costs=np.full(n, penalty)
            )
            got = sum(p.cost for p in plan.purchases) + penalty * len(plan.purchases)
            self.assertAlmostEqual(got, expected, places=6, msg=(positions, prices, route, range_miles, penalty))
            checked += 1
        self.assertGreater(checked, 150)

    def test_stop_cost_removes_small_top_ups(self):
        # Pure cheapest: a tiny top-up at the $3.00 station to reach $2.95.
        positions, prices = [0, 200, 210], [3.10, 3.00, 2.95]
        cheapest = optimise(positions, prices, 600, range_miles=500, mpg=10)
        self.assertEqual(len(cheapest.purchases), 3)
        practical = optimise(positions, prices, 600, range_miles=500, mpg=10, stop_costs=np.full(3, 15.0))
        self.assertEqual(len(practical.purchases), 2)
        self.assertLess(cheapest.total_cost, practical.total_cost)

    def test_uses_the_whole_tank_when_stations_are_exactly_range_apart(self):
        positions = list(range(0, 3000, 100))
        plan = optimise(positions, [3.0] * len(positions), 3000, range_miles=500, mpg=10, stop_costs=np.full(30, 1e4))
        self.assertEqual([p.position_miles for p in plan.purchases], [0, 500, 1000, 1500, 2000, 2500])

    def test_detour_cost_prefers_the_station_on_the_highway(self):
        # Same price; the second is 8 miles off the road (16 miles round trip).
        positions, prices = [0, 300, 300], [3.0, 3.0, 3.0]
        detour = np.array([0.0, 0.0, 2 * 8 * 3.0 / 10]) + 15
        plan = optimise(positions, prices, 700, range_miles=500, mpg=10, stop_costs=detour)
        self.assertEqual([p.station for p in plan.purchases], [0, 1])
