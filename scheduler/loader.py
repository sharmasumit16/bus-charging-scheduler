"""
Scenario loading.

A scenario file is JSON. It carries the *whole world* — physics, route(s),
stations, operators, weights and buses — so the engine reads one file and needs
nothing else. To keep each scenario small, a scenario may reference a shared
`world` file (the route/physics/operators that rarely change) and only spell out
the buses + weights that make it distinct. Inline overrides are merged on top,
so a scenario can, e.g., double the chargers at one station without editing the
shared world.

Times are written human-friendly ("19:00", or "19:00+1d") and parsed to integer
minutes from the scenario epoch.
"""
from __future__ import annotations

import json
import os
from typing import Dict, List

from .domain import (Bus, Node, Operator, Physics, Route, Scenario, Weights)


def parse_clock(value) -> int:
    """Parse a departure time into minutes from epoch.

    Accepts an int (already minutes), "HH:MM", or "HH:MM+Nd" for a later day.
    """
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    day = 0
    if "+" in text:
        text, day_part = text.split("+")
        day = int(day_part.rstrip("dD"))
    hh, mm = text.split(":")
    return day * 24 * 60 + int(hh) * 60 + int(mm)


def _physics(d: dict) -> Physics:
    return Physics(
        battery_range_km=d.get("battery_range_km", 240.0),
        charge_minutes=d.get("charge_minutes", 25.0),
        speed_kmph=d.get("speed_kmph", 60.0),
    )


def _routes(route_list: List[dict]) -> Dict[str, Route]:
    routes: Dict[str, Route] = {}
    for r in route_list:
        nodes = tuple(
            Node(
                id=n["id"],
                distance_from_start_km=float(n["distance_from_start_km"]),
                is_station=bool(n.get("is_station", False)),
                chargers=int(n.get("chargers", 0)),
            )
            for n in r["nodes"]
        )
        routes[r["id"]] = Route(id=r["id"], nodes=nodes)
    return routes


def _operators(op_list: List[dict]) -> Dict[str, Operator]:
    return {
        o["id"]: Operator(id=o["id"], name=o.get("name", o["id"]),
                          priority=float(o.get("priority", 1.0)))
        for o in op_list
    }


def _deep_merge(base: dict, override: dict) -> dict:
    """Merge override onto base recursively (override wins). Lists are replaced,
    not concatenated — simplest predictable semantics."""
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_scenario(path: str) -> Scenario:
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    # Resolve a referenced shared world file, if any.
    world_ref = raw.get("world")
    if world_ref:
        world_path = os.path.join(os.path.dirname(path), world_ref)
        with open(world_path, "r", encoding="utf-8") as f:
            world = json.load(f)
        raw = _deep_merge(world, {k: v for k, v in raw.items() if k != "world"})

    physics = _physics(raw.get("physics", {}))
    routes = _routes(raw["routes"])
    operators = _operators(raw.get("operators", []))
    weights = Weights(values=dict(raw.get("weights", {})))

    buses = tuple(
        Bus(
            id=b["id"],
            operator_id=b["operator"],
            route_id=b.get("route", next(iter(routes))),
            origin_id=b["origin"],
            destination_id=b["destination"],
            departure_min=parse_clock(b["departure"]),
            start_range_km=b.get("start_range_km"),
            attrs=b.get("attrs", {}),
        )
        for b in raw["buses"]
    )

    return Scenario(
        id=raw.get("id", os.path.splitext(os.path.basename(path))[0]),
        name=raw.get("name", raw.get("id", "scenario")),
        description=raw.get("description", ""),
        physics=physics,
        routes=routes,
        operators=operators,
        buses=buses,
        weights=weights,
    )


def list_scenarios(data_dir: str) -> List[str]:
    """Paths of all scenario files (scenario_*.json) in a directory, sorted."""
    out = [
        os.path.join(data_dir, f)
        for f in os.listdir(data_dir)
        if f.startswith("scenario_") and f.endswith(".json")
    ]
    return sorted(out)
