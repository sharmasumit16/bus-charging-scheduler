"""
Output data structures — what the scheduler *produces*.

Kept deliberately separate from the input domain: a scenario describes the
world, a schedule describes the decision. The UI renders these objects directly
(per-bus timetable, per-station order), so they double as the public contract of
the engine.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


def fmt_clock(minutes: Optional[float]) -> str:
    """Format integer-ish minutes-from-epoch as HH:MM, with a (+Nd) day suffix
    once we roll past midnight. Trips can be ~10h and depart at 21:15, so
    arrivals routinely cross into the next day — we show that rather than
    silently wrapping."""
    if minutes is None:
        return "—"
    m = int(round(minutes))
    day, rem = divmod(m, 24 * 60)
    hh, mm = divmod(rem, 60)
    base = f"{hh:02d}:{mm:02d}"
    return base if day == 0 else f"{base} (+{day}d)"


@dataclass
class ChargeStop:
    """One charging visit in a bus's journey."""

    station_id: str
    arrive_min: float       # when the bus physically reached the station
    start_min: float        # when it actually started charging (after any wait)
    end_min: float          # when charging finished (start + charge_minutes)
    depart_min: float       # when it left (== end_min today; modelled separately
                            # so a future "rest"/"dwell" rule has somewhere to go)

    @property
    def wait_min(self) -> float:
        return self.start_min - self.arrive_min


@dataclass
class BusSchedule:
    """The full computed plan + timeline for one bus."""

    bus_id: str
    operator_id: str
    route_id: str
    origin_id: str
    destination_id: str
    departure_min: int
    stops: List[ChargeStop] = field(default_factory=list)
    arrival_min: Optional[float] = None
    feasible: bool = True
    note: str = ""

    @property
    def plan(self) -> List[str]:
        """Which stations this bus charges at, in order."""
        return [s.station_id for s in self.stops]

    @property
    def total_wait_min(self) -> float:
        return sum(s.wait_min for s in self.stops)

    @property
    def total_trip_min(self) -> Optional[float]:
        if self.arrival_min is None:
            return None
        return self.arrival_min - self.departure_min


@dataclass
class StationCharge:
    """One charging session, from a station's point of view (for the per-station
    ordering view)."""

    order: int
    bus_id: str
    operator_id: str
    arrive_min: float
    start_min: float
    end_min: float

    @property
    def wait_min(self) -> float:
        return self.start_min - self.arrive_min


@dataclass
class Schedule:
    """The complete result of scheduling one scenario."""

    scenario_id: str
    buses: Dict[str, BusSchedule] = field(default_factory=dict)
    # station_id -> ordered list of charging sessions at that station
    stations: Dict[str, List[StationCharge]] = field(default_factory=dict)

    # -- convenience roll-ups used by the UI / tests -------------------- #
    @property
    def total_network_time_min(self) -> float:
        return sum(b.total_trip_min or 0 for b in self.buses.values())

    @property
    def total_wait_min(self) -> float:
        return sum(b.total_wait_min for b in self.buses.values())

    @property
    def max_wait_min(self) -> float:
        waits = [s.wait_min for b in self.buses.values() for s in b.stops]
        return max(waits) if waits else 0.0

    @property
    def all_feasible(self) -> bool:
        return all(b.feasible for b in self.buses.values())
