"""
Domain model for the bus charging scheduler.

Everything the scheduler reasons about is described here as plain, immutable
data. The guiding principle: *the world is data, not code*. The route, the
stations, the battery physics, the operators and the buses are all values that
arrive from a scenario file — the engine never hard-codes "4 stations" or
"240 km" or "Bengaluru/Kochi". Growing the world (more stations, more chargers,
a new route, a fourth operator) is therefore a data change, not a code change.

Times are represented internally as **integer minutes** from a scenario epoch
(midnight of day 0). This keeps arithmetic exact and direction-agnostic; the UI
formats minutes back into HH:MM for humans (see results.fmt_clock).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


# --------------------------------------------------------------------------- #
# Physics / world constants
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Physics:
    """Tunable physical constants of the fleet and chargers.

    None of these are baked into the engine — they ride in on the scenario, so
    a different battery chemistry or a faster charger is purely a data edit.
    """

    battery_range_km: float = 240.0
    charge_minutes: float = 25.0          # fixed top-up time, to full
    speed_kmph: float = 60.0              # consistent speed for all buses

    def travel_minutes(self, distance_km: float) -> float:
        """Minutes to cover `distance_km` at the fleet's constant speed."""
        return distance_km / self.speed_kmph * 60.0


# --------------------------------------------------------------------------- #
# Route & stations
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Node:
    """A point on the route line.

    `is_station` marks whether the node has chargers and therefore participates
    in scheduling. Endpoints (Bengaluru, Kochi) are nodes with is_station=False
    — they exist on the line so we can measure distance, but the scheduler never
    queues anyone there.
    """

    id: str
    distance_from_start_km: float    # cumulative distance along the canonical route
    is_station: bool = False
    chargers: int = 0                # number of parallel chargers at this node


@dataclass(frozen=True)
class Route:
    """An ordered line of nodes. The canonical direction is index 0 -> N-1.

    A scenario may carry several routes (keyed by id); each bus names the route
    it runs on. With a single route this is just "the route", but the model is
    already multi-route ready.
    """

    id: str
    nodes: Tuple[Node, ...]

    # -- lookups ---------------------------------------------------------- #
    def index_of(self, node_id: str) -> int:
        for i, n in enumerate(self.nodes):
            if n.id == node_id:
                return i
        raise KeyError(f"node {node_id!r} not on route {self.id!r}")

    def distance_between(self, i: int, j: int) -> float:
        """Absolute distance between two node indices (direction-independent)."""
        return abs(self.nodes[j].distance_from_start_km
                   - self.nodes[i].distance_from_start_km)


@dataclass(frozen=True)
class Operator:
    """A fleet operator. Carries an optional weight multiplier so an individual
    operator can be prioritised (SLA, contract) without touching engine code."""

    id: str
    name: str
    priority: float = 1.0


# --------------------------------------------------------------------------- #
# Buses
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Bus:
    """A single trip request.

    Direction is expressed as origin -> destination *node ids*, not an enum.
    "Bengaluru->Kochi" and "Kochi->Bengaluru" are just two (origin, destination)
    pairs; a bus that starts mid-route, or a future third endpoint, needs no new
    code. `attrs` is an open bag for fields that future rules will read
    (priority flag, passenger load, vehicle type, ...) without a schema change.
    """

    id: str
    operator_id: str
    route_id: str
    origin_id: str
    destination_id: str
    departure_min: int                       # minutes from scenario epoch
    start_range_km: Optional[float] = None   # defaults to full battery if None
    attrs: Dict[str, object] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Weights — the soft-rule tuning surface
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Weights:
    """Soft-rule weights.

    This is the *one obvious place* a weight lives. It is a thin wrapper over a
    dict so that adding a brand-new soft rule means adding a key here (or just
    putting it in the scenario JSON) — never editing the engine. `get` returns
    a default of 1.0 for any unknown rule so a freshly added rule is active
    out-of-the-box.
    """

    values: Dict[str, float] = field(default_factory=dict)

    def get(self, rule_name: str, default: float = 1.0) -> float:
        return float(self.values.get(rule_name, default))


# --------------------------------------------------------------------------- #
# Scenario — the top-level input the engine consumes
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Scenario:
    """A fully-described situation: the world + the buses + the weights.

    This *is* the data structure the assignment asks for. One scenario file
    deserialises into exactly this object (see loader.py).
    """

    id: str
    name: str
    description: str
    physics: Physics
    routes: Dict[str, Route]
    operators: Dict[str, Operator]
    buses: Tuple[Bus, ...]
    weights: Weights

    def route_for(self, bus: Bus) -> Route:
        return self.routes[bus.route_id]

    def operator_for(self, bus: Bus) -> Operator:
        # Tolerate buses referencing an operator not pre-declared: synthesise a
        # default so a new operator in the bus list never crashes the load.
        return self.operators.get(
            bus.operator_id, Operator(bus.operator_id, bus.operator_id)
        )

    # All station node-ids across all routes, in canonical order, de-duplicated.
    def station_ids(self) -> List[str]:
        seen: List[str] = []
        for route in self.routes.values():
            for n in route.nodes:
                if n.is_station and n.id not in seen:
                    seen.append(n.id)
        return seen
