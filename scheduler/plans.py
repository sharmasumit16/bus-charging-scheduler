"""
Charging-plan enumeration.

A *charging plan* is the ordered subset of stations a bus stops to charge at.
This module answers one question for a given bus: **which plans are physically
feasible**, i.e. never let the bus exceed its range between consecutive charges
(or between start/first-charge and last-charge/destination)?

It is deliberately dumb about contention and timing — it only knows geometry and
range. The engine then *chooses* among the feasible plans using the soft rules.
Separating "what is legal" (here) from "what is best" (engine) is what lets us
add timing/fairness rules without ever touching the range maths, and vice-versa.
"""
from __future__ import annotations

from itertools import combinations
from typing import List

from .domain import Bus, Physics, Route


def stations_between(route: Route, origin_idx: int, dest_idx: int) -> List[int]:
    """Indices of station nodes strictly between origin and destination, in the
    bus's travel order. Works in either direction (origin_idx may be > dest_idx).
    """
    step = 1 if dest_idx > origin_idx else -1
    out = []
    i = origin_idx + step
    while i != dest_idx:
        if route.nodes[i].is_station:
            out.append(i)
        i += step
    return out


def _legs_ok(route: Route, stop_idxs: List[int], origin_idx: int,
             dest_idx: int, start_range_km: float, range_km: float) -> bool:
    """Check every leg between consecutive charge points obeys the range limit.

    The first leg may start with a partial charge (`start_range_km`); every leg
    after a charge starts full (`range_km`), since charging always fills to full.
    """
    points = [origin_idx] + stop_idxs + [dest_idx]
    for k in range(len(points) - 1):
        leg = route.distance_between(points[k], points[k + 1])
        budget = start_range_km if k == 0 else range_km
        if leg > budget + 1e-9:
            return False
    return True


def feasible_plans(bus: Bus, route: Route, physics: Physics,
                   max_extra_stops: int = 1) -> List[List[str]]:
    """All feasible charging plans for `bus`, as lists of station ids in travel
    order, sorted by number of stops (fewest first).

    We enumerate from the minimum number of stops upward and stop once we have
    plans, plus up to `max_extra_stops` more stops (a bus *may* choose to charge
    an extra time to dodge a busy station — that flexibility is what the soft
    rules exploit). With a handful of stations this enumeration is trivially
    cheap; for very long routes it can be swapped for a shortest-path/DP variant
    behind this same signature without the engine noticing.
    """
    origin_idx = route.index_of(bus.origin_id)
    dest_idx = route.index_of(bus.destination_id)
    candidate_idxs = stations_between(route, origin_idx, dest_idx)
    start_range = bus.start_range_km if bus.start_range_km is not None \
        else physics.battery_range_km

    plans: List[List[str]] = []
    min_found: int | None = None

    for k in range(0, len(candidate_idxs) + 1):
        if min_found is not None and k > min_found + max_extra_stops:
            break
        for combo in combinations(candidate_idxs, k):
            combo_list = list(combo)  # already in travel order
            if _legs_ok(route, combo_list, origin_idx, dest_idx,
                        start_range, physics.battery_range_km):
                plans.append([route.nodes[i].id for i in combo_list])
                if min_found is None:
                    min_found = k

    return plans
