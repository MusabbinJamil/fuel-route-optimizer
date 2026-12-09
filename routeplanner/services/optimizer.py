"""Cheapest refuelling plan along a fixed route.

The problem: stations sit at known positions along the route, each with a
price. The tank holds ``range_miles`` worth of fuel. Choose where to stop
and how much to buy so the trip costs as little as possible.

Two steps:

``choose_stops`` picks *where* to stop. A dynamic program over (station,
fuel in tank) minimises fuel cost plus a fixed cost per stop (the time a
stop takes, and the fuel spent leaving the highway to reach the station).
Without that cost the cheapest plan makes many tiny top-ups that save cents
(New York to Los Angeles needs 20 stops); with it you get a plan a driver
would follow. With all stop costs at zero the result is the pure cheapest plan.

``plan_fuel_stops`` decides *how much* to buy at the chosen stations, with a
greedy rule that is optimal for a fixed set of stations (the classic "gas
station problem"; see Khuller, Malekian & Mestre, *To fill or not to fill*,
2007). At each station:

1. If a cheaper station is within range, buy only enough to reach the
   first such station.
2. Otherwise, if the destination is within range, buy only enough to
   finish the trip.
3. Otherwise, fill the tank and drive to the cheapest station within range.

``tests/test_optimizer.py`` checks both steps against an exhaustive search
on random instances.

Starting fuel: the truck starts with just enough fuel to reach the first
station on the route, and that fuel is costed at the first station's price.
Every mile of the trip is paid for, so ``total_gallons`` equals
route miles / mpg exactly.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

_EPS = 1e-9


class InfeasibleRouteError(Exception):
    """A stretch of road longer than the vehicle's range has no station."""

    def __init__(self, gap_start_miles: float, gap_end_miles: float, range_miles: float):
        self.gap_start_miles = gap_start_miles
        self.gap_end_miles = gap_end_miles
        super().__init__(
            f"No fuel station between mile {gap_start_miles:.0f} and mile {gap_end_miles:.0f} "
            f"({gap_end_miles - gap_start_miles:.0f} miles, vehicle range {range_miles:.0f})."
        )


@dataclass(frozen=True)
class Purchase:
    station: int  # index into the caller's arrays
    position_miles: float
    price: float
    gallons: float
    fuel_on_arrival_gallons: float
    fuel_on_departure_gallons: float

    @property
    def cost(self) -> float:
        return self.gallons * self.price


@dataclass(frozen=True)
class FuelPlan:
    route_miles: float
    mpg: float
    purchases: list[Purchase] = field(default_factory=list)
    starting_fuel_gallons: float = 0.0
    starting_fuel_price: float = 0.0

    @property
    def starting_fuel_cost(self) -> float:
        return self.starting_fuel_gallons * self.starting_fuel_price

    @property
    def purchased_gallons(self) -> float:
        return sum(p.gallons for p in self.purchases)

    @property
    def total_gallons(self) -> float:
        return self.starting_fuel_gallons + self.purchased_gallons

    @property
    def total_cost(self) -> float:
        return self.starting_fuel_cost + sum(p.cost for p in self.purchases)


def _next_cheaper(prices: np.ndarray) -> np.ndarray:
    """For each station, the index of the next station with a strictly lower price."""
    n = len(prices)
    result = np.full(n, n, dtype=np.int64)
    stack: list[int] = []
    for i, price in enumerate(prices):
        while stack and prices[stack[-1]] > price:
            result[stack.pop()] = i
        stack.append(i)
    return result


def plan_fuel_stops(
    positions: np.ndarray,
    prices: np.ndarray,
    route_miles: float,
    *,
    range_miles: float,
    mpg: float,
) -> FuelPlan:
    """Return the cheapest plan to cover ``route_miles``.

    ``positions`` are miles from the start along the route (0 to
    route_miles) and ``prices`` are dollars per gallon. Raises
    ``InfeasibleRouteError`` when a gap between stations exceeds the range.
    """
    positions = np.asarray(positions, dtype=float)
    prices = np.asarray(prices, dtype=float)
    if route_miles <= _EPS:
        return FuelPlan(route_miles=0.0, mpg=mpg)
    if len(positions) == 0:
        raise InfeasibleRouteError(0.0, route_miles, range_miles)

    # Sort by position; among stations at the same spot, cheapest first.
    order = np.lexsort((prices, positions))
    pos, price = positions[order], prices[order]
    n = len(pos)

    if pos[0] > range_miles + _EPS:
        raise InfeasibleRouteError(0.0, float(pos[0]), range_miles)

    next_cheaper = _next_cheaper(price)
    purchases: list[Purchase] = []
    i, fuel = 0, 0.0  # fuel is measured in miles of range
    while True:
        here = pos[i]
        j = next_cheaper[i]
        if j < n and pos[j] - here <= range_miles + _EPS:
            target, need = int(j), pos[j] - here
        elif route_miles - here <= range_miles + _EPS:
            target, need = None, route_miles - here
        else:
            end = int(np.searchsorted(pos, here + range_miles + _EPS, side="right"))
            if end <= i + 1:
                gap_end = pos[i + 1] if i + 1 < n else route_miles
                raise InfeasibleRouteError(float(here), float(gap_end), range_miles)
            target = i + 1 + int(np.argmin(price[i + 1 : end]))
            need = range_miles  # fill up

        buy = max(0.0, need - fuel)
        if buy > _EPS:
            purchases.append(
                Purchase(
                    station=int(order[i]),
                    position_miles=float(here),
                    price=float(price[i]),
                    gallons=buy / mpg,
                    fuel_on_arrival_gallons=fuel / mpg,
                    fuel_on_departure_gallons=(fuel + buy) / mpg,
                )
            )
        fuel += buy
        if target is None:
            break
        fuel -= pos[target] - here
        i = target

    return FuelPlan(
        route_miles=float(route_miles),
        mpg=mpg,
        purchases=purchases,
        starting_fuel_gallons=float(pos[0]) / mpg,
        starting_fuel_price=float(price[0]),
    )


def choose_stops(
    positions: np.ndarray,
    prices: np.ndarray,
    route_miles: float,
    stop_costs: np.ndarray,
    *,
    capacity_miles: int,
    mpg: float,
) -> np.ndarray:
    """Indices of the stations to stop at, minimising fuel cost + stop costs.

    Dynamic program over stations in route order and the fuel in the tank,
    in whole miles of range: at each station, either drive past or stop and
    fill to any level, paying the price per mile plus that station's fixed
    ``stop_costs`` (dollars). Positions are rounded to the mile. Cost is
    O(stations x capacity), about 15 ms for a coast-to-coast route.
    """
    positions = np.asarray(positions, dtype=float)
    prices = np.asarray(prices, dtype=float)
    stop_costs = np.asarray(stop_costs, dtype=float)
    order = np.lexsort((prices, positions))
    total = int(round(route_miles))
    pos = np.clip(np.rint(positions[order]).astype(np.int64), 0, total)
    per_mile = prices[order] / mpg
    fixed = stop_costs[order]
    capacity = int(capacity_miles)
    n = len(pos)
    levels = np.arange(capacity + 1)

    if n == 0 or pos[0] > capacity:
        return np.arange(n)  # let plan_fuel_stops report the gap
    arrival = np.full(capacity + 1, np.inf)
    arrival[0] = 0.0  # reach the first station with an empty tank
    choice = np.full((n, capacity + 1), -1, dtype=np.int32)
    after = arrival
    for i in range(n):
        # Stopping and leaving with g: cheapest arrival level f <= g, plus
        # (g - f) miles of fuel at this price, plus the fixed stop cost.
        values = arrival - levels * per_mile[i]
        best = np.minimum.accumulate(values)
        source = np.maximum.accumulate(np.where(values <= best, levels, 0))
        stopping = best + levels * per_mile[i] + fixed[i]
        stop_here = stopping < arrival
        after = np.where(stop_here, stopping, arrival)
        choice[i] = np.where(stop_here, source, -1)
        if i + 1 < n:
            hop = pos[i + 1] - pos[i]
            arrival = np.full(capacity + 1, np.inf)
            if hop <= capacity:
                arrival[: capacity + 1 - hop] = after[hop:]

    need = total - pos[-1]
    if need > capacity or not np.isfinite(after[need:]).any():
        return np.arange(n)  # infeasible: let plan_fuel_stops report the gap
    level = need + int(np.argmin(after[need:]))
    chosen = []
    for i in range(n - 1, -1, -1):
        if choice[i, level] >= 0:
            chosen.append(i)
            level = int(choice[i, level])
        if i > 0:
            level += int(pos[i] - pos[i - 1])
    return np.sort(order[chosen])


def optimise(
    positions: np.ndarray,
    prices: np.ndarray,
    route_miles: float,
    *,
    range_miles: float,
    mpg: float,
    stop_costs: np.ndarray | None = None,
) -> FuelPlan:
    """Choose stops (when stopping has a cost), then the gallons at each.

    ``FuelPlan.purchases[*].station`` indexes the arrays passed in here.
    """
    positions = np.asarray(positions, dtype=float)
    prices = np.asarray(prices, dtype=float)
    if stop_costs is None or not np.any(stop_costs):
        return plan_fuel_stops(positions, prices, route_miles, range_miles=range_miles, mpg=mpg)

    stop_costs = np.asarray(stop_costs, dtype=float)
    # Rounding positions to the mile can, rarely, make the chosen stations
    # a fraction of a mile too far apart; then plan again with a one-mile
    # smaller tank, and as a last resort use every station.
    for margin in (0, 1):
        chosen = choose_stops(
            positions, prices, route_miles, stop_costs, capacity_miles=int(range_miles) - margin, mpg=mpg
        )
        try:
            plan = plan_fuel_stops(positions[chosen], prices[chosen], route_miles, range_miles=range_miles, mpg=mpg)
            break
        except InfeasibleRouteError:
            continue
    else:
        chosen = np.arange(len(positions))
        plan = plan_fuel_stops(positions, prices, route_miles, range_miles=range_miles, mpg=mpg)
    purchases = [
        Purchase(
            station=int(chosen[p.station]),
            position_miles=p.position_miles,
            price=p.price,
            gallons=p.gallons,
            fuel_on_arrival_gallons=p.fuel_on_arrival_gallons,
            fuel_on_departure_gallons=p.fuel_on_departure_gallons,
        )
        for p in plan.purchases
    ]
    return FuelPlan(
        route_miles=plan.route_miles,
        mpg=mpg,
        purchases=purchases,
        starting_fuel_gallons=plan.starting_fuel_gallons,
        starting_fuel_price=plan.starting_fuel_price,
    )
