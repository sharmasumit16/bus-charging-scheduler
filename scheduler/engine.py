"""
The scheduling engine.

Approach: a **priority-dispatch discrete-event simulation**.

* Each charger is a unit-capacity resource (a station can hold several in the
  data model; today they hold one). Buses flow through the network as timed
  events.
* When a charger frees and several buses are waiting, the engine asks the
  *rule framework* (rules.py) for each waiting bus's priority and dispatches the
  highest. The weights in the scenario decide what "highest" means — so changing
  a weight changes the order, and adding a rule changes the order, with no edit
  here.
* Which stations a bus uses (its charging plan) is chosen up front from the
  feasible set (plans.py) with a load-balancing tie-break, so buses spread
  across equivalent station choices instead of all piling onto one.

The engine is pure mechanism: it enforces the structural hard rules by
construction (range — only feasible plans are ever chosen; route order — plans
are in travel order; one-bus-per-charger — resource capacity; fixed charge time
— a constant from physics) and delegates *all policy* to the rules module.

Why a simulation rather than a CP-SAT/MILP solve? See ARCHITECTURE.md — short
version: the objective is a soft, frequently-reweighted blend with rules added
monthly, and operators need a per-decision *explanation* ("why did this bus go
first?"). A transparent priority simulation gives fast, explainable, always-
feasible schedules and lets a new rule slot in as one function. The same data
model feeds a CP-SAT backend later if provable optimality becomes the goal.
"""
from __future__ import annotations

import heapq
import itertools
from typing import Dict, List, Optional, Tuple

from .domain import Bus, Route, Scenario
from .plans import feasible_plans
from .results import BusSchedule, ChargeStop, Schedule, StationCharge
from .rules import Candidate, EngineState, passes_hard_rules, priority


# Event kinds
_ARRIVAL = "arrival"
_FREE = "free"


class _BusRun:
    """Mutable per-bus runtime state during the simulation."""

    def __init__(self, bus: Bus, route: Route, plan_idxs: List[int],
                 charge_minutes: float):
        self.bus = bus
        self.route = route
        self.origin_idx = route.index_of(bus.origin_id)
        self.dest_idx = route.index_of(bus.destination_id)
        self.plan_idxs = plan_idxs                 # route indices of charge stops
        self.charge_minutes = charge_minutes
        self.next_stop = 0                          # which plan entry is next
        self.sched = BusSchedule(
            bus_id=bus.id, operator_id=bus.operator_id, route_id=bus.route_id,
            origin_id=bus.origin_id, destination_id=bus.destination_id,
            departure_min=bus.departure_min,
        )
        # Sequence of route indices visited, for travel-time maths.
        self.points = [self.origin_idx] + plan_idxs + [self.dest_idx]
        # Nominal (zero-wait) arrival time at each charge stop; the engine fills
        # this in once it can convert leg distances to minutes via physics.
        self.nominal_arrive: List[float] = []

    def leg_distance(self, k: int) -> float:
        """Distance of the k-th leg (point k -> point k+1)."""
        return self.route.distance_between(self.points[k], self.points[k + 1])


class _Station:
    def __init__(self, station_id: str, chargers: int):
        self.id = station_id
        # free time of each charger (the clock value at which it becomes idle)
        self.chargers_free: List[float] = [float("-inf")] * max(1, chargers)
        self.waiting: List[Candidate] = []
        self.log: List[StationCharge] = []


def _choose_plans(scenario: Scenario) -> Dict[str, List[int]]:
    """Pick one feasible charging plan per bus, balancing station load.

    Process buses in departure order; for each, take the feasible plans with the
    fewest stops and choose the one whose stations are least loaded so far. This
    is a cheap, deterministic heuristic that keeps minimal-charge plans (faster
    trips) while spreading buses across equivalent station choices.
    """
    load: Dict[str, int] = {}
    chosen: Dict[str, List[int]] = {}
    for bus in sorted(scenario.buses, key=lambda b: (b.departure_min, b.id)):
        route = scenario.route_for(bus)
        plans = feasible_plans(bus, route, scenario.physics)
        if not plans:
            chosen[bus.id] = []          # infeasible; engine will flag it
            continue
        fewest = len(plans[0])
        candidates = [p for p in plans if len(p) == fewest]
        # lowest summed load, tie-break lexicographically for determinism
        best = min(candidates,
                   key=lambda p: (sum(load.get(s, 0) for s in p), p))
        for s in best:
            load[s] = load.get(s, 0) + 1
        chosen[bus.id] = [route.index_of(s) for s in best]
    return chosen


def schedule_scenario(scenario: Scenario) -> Schedule:
    """Run the full scheduler for a scenario and return the computed Schedule."""
    physics = scenario.physics
    charge_min = physics.charge_minutes

    plan_idxs = _choose_plans(scenario)
    runs: Dict[str, _BusRun] = {}
    stations: Dict[str, _Station] = {}

    # Build station resources from whatever stations the routes declare.
    for route in scenario.routes.values():
        for n in route.nodes:
            if n.is_station and n.id not in stations:
                stations[n.id] = _Station(n.id, n.chargers)

    state = EngineState(scenario=scenario)

    # Event queue: (time, seq, kind, payload). seq keeps ordering deterministic.
    heap: List[Tuple[float, int, str, dict]] = []
    counter = itertools.count()

    def push(time: float, kind: str, payload: dict) -> None:
        heapq.heappush(heap, (time, next(counter), kind, payload))

    def travel(distance_km: float) -> float:
        return physics.travel_minutes(distance_km)

    # ---- seed each bus -------------------------------------------------- #
    for bus in scenario.buses:
        route = scenario.route_for(bus)
        run = _BusRun(bus, route, plan_idxs.get(bus.id, []), charge_min)
        runs[bus.id] = run

        if not run.plan_idxs:
            # No feasible plan (or none needed). If the direct leg is within
            # range, it simply arrives; otherwise it's flagged infeasible.
            direct = route.distance_between(run.origin_idx, run.dest_idx)
            start_range = (bus.start_range_km if bus.start_range_km is not None
                           else physics.battery_range_km)
            if direct <= start_range + 1e-9:
                run.sched.arrival_min = bus.departure_min + travel(direct)
            else:
                run.sched.feasible = False
                run.sched.note = "No feasible charging plan within range."
            continue

        # Fill nominal arrival times now that we can compute travel.
        run.nominal_arrive = []
        t = float(bus.departure_min)
        for k in range(len(run.plan_idxs)):
            t += travel(run.leg_distance(k))
            run.nominal_arrive.append(t)
            t += charge_min

        first_arrival = bus.departure_min + travel(run.leg_distance(0))
        push(first_arrival, _ARRIVAL,
             {"bus_id": bus.id, "stop_index": 0})

    # ---- dispatch helper ------------------------------------------------ #
    def try_dispatch(station: _Station, now: float) -> None:
        # Dispatch as long as a charger is free at `now` and someone is waiting.
        while station.waiting:
            # earliest-free charger
            idx = min(range(len(station.chargers_free)),
                      key=lambda i: station.chargers_free[i])
            if station.chargers_free[idx] > now + 1e-9:
                break  # no charger available yet; a FREE event will retrigger

            # Refresh each waiting bus's clock to *now* so wait/delay-based
            # scores reflect the dispatch moment, not when it arrived.
            for c in station.waiting:
                c.now_min = now

            # Filter to candidates allowed by hard rules, then pick highest
            # priority. Deterministic tie-break: earlier arrival, then earlier
            # departure, then id.
            eligible = [c for c in station.waiting
                        if passes_hard_rules(c, state)]
            if not eligible:
                break
            best = max(
                eligible,
                key=lambda c: (priority(c, state),
                               -c.arrive_min,
                               -c.bus.departure_min,
                               # negate id via tuple of ord for stable order
                               tuple(-ord(ch) for ch in c.bus.id)),
            )
            station.waiting.remove(best)

            start = now
            end = start + charge_min
            station.chargers_free[idx] = end

            run = runs[best.bus.id]
            stop = ChargeStop(
                station_id=station.id, arrive_min=best.arrive_min,
                start_min=start, end_min=end, depart_min=end,
            )
            run.sched.stops.append(stop)

            # Record in the station's ordered log.
            station.log.append(StationCharge(
                order=len(station.log) + 1, bus_id=best.bus.id,
                operator_id=best.operator.id, arrive_min=best.arrive_min,
                start_min=start, end_min=end,
            ))

            # Update aggregate fairness state.
            state.operator_delay[best.operator.id] = (
                state.operator_delay.get(best.operator.id, 0.0)
                + best.wait_so_far_min)
            state.operator_charges[best.operator.id] = (
                state.operator_charges.get(best.operator.id, 0) + 1)

            # Schedule the freeing of this charger.
            push(end, _FREE, {"station_id": station.id})

            # Advance the bus to its next leg.
            run.next_stop += 1
            k = run.next_stop  # leg index from this stop to the next point
            next_leg = travel(run.leg_distance(k))
            if run.next_stop < len(run.plan_idxs):
                push(end + next_leg, _ARRIVAL,
                     {"bus_id": run.bus.id, "stop_index": run.next_stop})
            else:
                run.sched.arrival_min = end + next_leg  # final leg to destination

    # ---- main loop ------------------------------------------------------ #
    while heap:
        time, _, kind, payload = heapq.heappop(heap)
        if kind == _ARRIVAL:
            run = runs[payload["bus_id"]]
            k = payload["stop_index"]
            station = stations[run.route.nodes[run.plan_idxs[k]].id]
            cand = Candidate(
                bus=run.bus,
                operator=scenario.operator_for(run.bus),
                station_id=station.id,
                now_min=time,
                arrive_min=time,
                nominal_arrive_min=run.nominal_arrive[k],
                stop_index=k,
            )
            station.waiting.append(cand)
            try_dispatch(station, time)
        elif kind == _FREE:
            station = stations[payload["station_id"]]
            try_dispatch(station, time)

    # ---- assemble result ------------------------------------------------ #
    result = Schedule(scenario_id=scenario.id)
    for bus_id, run in runs.items():
        result.buses[bus_id] = run.sched
    for sid, st in stations.items():
        result.stations[sid] = st.log
    return result
