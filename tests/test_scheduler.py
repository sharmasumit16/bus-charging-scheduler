"""
Tests for the scheduler: hard-rule correctness, feasibility, determinism, and
weight sensitivity. Run with:  python -m pytest -q   (or: python tests/test_scheduler.py)
"""
import dataclasses
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scheduler import (load_scenario, list_scenarios, schedule_scenario,  # noqa
                       Weights)
from scheduler.plans import feasible_plans  # noqa

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def _all_scenarios():
    return [load_scenario(p) for p in list_scenarios(DATA)]


def test_all_scenarios_feasible_and_respect_range():
    """Every bus in every scenario gets a feasible plan and no leg exceeds the
    battery range (the core hard rule)."""
    for sc in _all_scenarios():
        res = schedule_scenario(sc)
        assert res.all_feasible, f"{sc.id} produced an infeasible schedule"
        for b in res.buses.values():
            route = sc.routes[b.route_id]
            pts = [b.origin_id] + b.plan + [b.destination_id]
            idxs = [route.index_of(p) for p in pts]
            for k in range(len(idxs) - 1):
                leg = route.distance_between(idxs[k], idxs[k + 1])
                assert leg <= sc.physics.battery_range_km + 1e-9, (
                    f"{b.bus_id} leg {pts[k]}->{pts[k+1]} = {leg}km > range")


def test_min_two_charges_for_full_trip():
    """A full Bengaluru<->Kochi trip (540km) must charge at least twice."""
    for sc in _all_scenarios():
        res = schedule_scenario(sc)
        for b in res.buses.values():
            assert len(b.plan) >= 2, f"{b.bus_id} charged < 2 times"


def test_one_bus_per_charger_no_overlap():
    """No two charging sessions overlap on the same single charger."""
    for sc in _all_scenarios():
        res = schedule_scenario(sc)
        for sid, sessions in res.stations.items():
            chargers = next(n.chargers for r in sc.routes.values()
                            for n in r.nodes if n.id == sid)
            if chargers != 1:
                continue
            ordered = sorted(sessions, key=lambda c: c.start_min)
            for a, b in zip(ordered, ordered[1:]):
                assert b.start_min >= a.end_min - 1e-9, (
                    f"overlap at {sid}: {a.bus_id} and {b.bus_id}")


def test_charge_duration_is_fixed():
    for sc in _all_scenarios():
        res = schedule_scenario(sc)
        for b in res.buses.values():
            for s in b.stops:
                assert abs((s.end_min - s.start_min) - sc.physics.charge_minutes) < 1e-9


def test_stations_visited_in_route_order():
    for sc in _all_scenarios():
        res = schedule_scenario(sc)
        for b in res.buses.values():
            route = sc.routes[b.route_id]
            o, d = route.index_of(b.origin_id), route.index_of(b.destination_id)
            step = 1 if d > o else -1
            seq = [route.index_of(s) for s in b.plan]
            ordered = seq == sorted(seq, reverse=(step < 0))
            assert ordered, f"{b.bus_id} visits stations out of route order: {b.plan}"


def test_determinism():
    """Same input -> identical output."""
    sc = load_scenario(os.path.join(DATA, "scenario_5.json"))
    r1 = schedule_scenario(sc)
    r2 = schedule_scenario(sc)
    for bid in r1.buses:
        assert r1.buses[bid].plan == r2.buses[bid].plan
        assert r1.buses[bid].arrival_min == r2.buses[bid].arrival_min


def test_weights_change_schedule():
    """Different weights must be able to produce a different schedule
    (the correctness signal the brief calls out)."""
    sc = load_scenario(os.path.join(DATA, "scenario_4.json"))

    def fingerprint(weights):
        sc2 = dataclasses.replace(sc, weights=Weights(values=weights))
        res = schedule_scenario(sc2)
        # operator -> total wait, a stable summary of the policy outcome
        agg = {}
        for b in res.buses.values():
            agg[b.operator_id] = agg.get(b.operator_id, 0.0) + b.total_wait_min
        return tuple(sorted(agg.items()))

    base = fingerprint({"individual": 1.0, "operator": 0.0, "overall": 1.0})
    heavy = fingerprint({"individual": 1.0, "operator": 8.0, "overall": 1.0})
    assert base != heavy, "weights had no effect on the schedule"


def test_feasible_plans_minimum_stops():
    """A full 540km trip needs exactly 2 stops minimum; plans are in travel order."""
    sc = load_scenario(os.path.join(DATA, "scenario_1.json"))
    bus = next(b for b in sc.buses if b.id == "bus-BK-01")
    plans = feasible_plans(bus, sc.route_for(bus), sc.physics)
    assert plans, "no feasible plans"
    assert len(plans[0]) == 2
    assert ["A", "C"] in plans and ["B", "D"] in plans


if __name__ == "__main__":
    import traceback
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
