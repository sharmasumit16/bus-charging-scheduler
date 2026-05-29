"""
The rule framework — the heart of "add a rule without rewriting the engine".

Two kinds of rule, both pluggable via a decorator:

* **Hard rules** (`@hard_rule`) are invariants the engine must never violate.
  Today the structural ones (range, route order, one-bus-per-charger, fixed
  charge time) are enforced by construction in the engine; this registry is for
  *additional* hard constraints that gate whether a bus may charge at a given
  station at a given time (e.g. "no charging during a maintenance window",
  "vehicle type X can't use station Y"). A hard rule returns True/False.

* **Soft rules** (`@soft_rule`) score a *candidate* — one waiting bus the engine
  is considering dispatching onto a just-freed charger. Higher score = stronger
  claim to go next. The engine computes, for every waiting bus,

        priority(bus) = Σ  weight[rule] * rule.score(candidate)
                       rules

  and dispatches the highest. Each soft rule names a weight key; the weight
  lives in the scenario (one obvious place). A rule whose weight is 0 is inert.

Adding a rule = write a small function and decorate it. The engine iterates
whatever is registered — it has no knowledge of the specific rules below.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from .domain import Bus, Operator, Scenario


# --------------------------------------------------------------------------- #
# Context objects passed to rules
# --------------------------------------------------------------------------- #
@dataclass
class Candidate:
    """One waiting bus being considered for a just-freed charger."""

    bus: Bus
    operator: Operator
    station_id: str
    now_min: float                 # the moment the charger became free
    arrive_min: float              # when this bus reached the station
    nominal_arrive_min: float      # when it *would* have arrived with zero waits
    stop_index: int                # which charge this is for the bus (0-based)

    @property
    def wait_so_far_min(self) -> float:
        """How long this bus has already been queueing at this charger."""
        return max(0.0, self.now_min - self.arrive_min)

    @property
    def delay_so_far_min(self) -> float:
        """Lateness vs the bus's contention-free ideal — folds in upstream waits
        so a bus that already lost time elsewhere is treated as more urgent."""
        return max(0.0, self.now_min - self.nominal_arrive_min)


@dataclass
class EngineState:
    """Aggregate, evolving state the soft rules read. Extend freely — a new rule
    that needs new aggregate state just reads a new field here."""

    scenario: Scenario
    # operator_id -> total delay (minutes) its buses have accumulated so far
    operator_delay: Dict[str, float] = field(default_factory=dict)
    # operator_id -> number of charges its buses have completed so far
    operator_charges: Dict[str, int] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Registries
# --------------------------------------------------------------------------- #
SoftScorer = Callable[[Candidate, EngineState], float]
HardCheck = Callable[[Candidate, EngineState], bool]


@dataclass
class SoftRule:
    name: str            # also the weight key
    fn: SoftScorer
    description: str = ""


@dataclass
class HardRule:
    name: str
    fn: HardCheck
    description: str = ""


SOFT_RULES: Dict[str, SoftRule] = {}
HARD_RULES: Dict[str, HardRule] = {}


def soft_rule(name: str, description: str = "") -> Callable[[SoftScorer], SoftScorer]:
    def deco(fn: SoftScorer) -> SoftScorer:
        SOFT_RULES[name] = SoftRule(name, fn, description)
        return fn
    return deco


def hard_rule(name: str, description: str = "") -> Callable[[HardCheck], HardCheck]:
    def deco(fn: HardCheck) -> HardCheck:
        HARD_RULES[name] = HardRule(name, fn, description)
        return fn
    return deco


# --------------------------------------------------------------------------- #
# Priority computation (engine calls this)
# --------------------------------------------------------------------------- #
def passes_hard_rules(cand: Candidate, state: EngineState) -> bool:
    return all(rule.fn(cand, state) for rule in HARD_RULES.values())


def priority(cand: Candidate, state: EngineState) -> float:
    """Weighted sum of all soft-rule scores. Higher = dispatch sooner."""
    w = state.scenario.weights
    return sum(w.get(rule.name) * rule.fn(cand, state)
               for rule in SOFT_RULES.values())


def explain(cand: Candidate, state: EngineState) -> Dict[str, float]:
    """Per-rule weighted contribution — used by the UI to justify an ordering."""
    w = state.scenario.weights
    return {rule.name: w.get(rule.name) * rule.fn(cand, state)
            for rule in SOFT_RULES.values()}


# --------------------------------------------------------------------------- #
# The default rule set (the three soft rules the spec names)
# --------------------------------------------------------------------------- #
# These are intentionally simple, monotonic, and bounded-ish. They are the *only*
# place the optimisation policy lives — the engine is pure mechanism.

@soft_rule(
    "individual",
    "No single bus should wait too long: the longer a bus has already waited / "
    "fallen behind its ideal, the stronger its claim to the charger.",
)
def individual_urgency(cand: Candidate, state: EngineState) -> float:
    # Lateness dominates raw wait, but raw wait is included so a bus that just
    # arrived into an empty-ideal still gains urgency the longer it sits.
    return cand.delay_so_far_min + 0.5 * cand.wait_so_far_min


@soft_rule(
    "operator",
    "Each operator's fleet should run smoothly as a group: boost the bus whose "
    "operator has accumulated the most delay so far, evening out fleets. Scaled "
    "by the operator's own priority multiplier.",
)
def operator_fairness(cand: Candidate, state: EngineState) -> float:
    accrued = state.operator_delay.get(cand.operator.id, 0.0)
    return accrued * cand.operator.priority


@soft_rule(
    "overall",
    "Total network time should be low: favour the bus that entered service "
    "earliest (smallest scheduled departure), which keeps global throughput "
    "FIFO-fair and stops late buses from starving early ones.",
)
def overall_throughput(cand: Candidate, state: EngineState) -> float:
    # Earlier departure -> higher score. We measure "seniority" as minutes since
    # the scenario's earliest departure and negate it: the earliest bus scores 0,
    # a bus departing 60 min later scores -60 (lower priority). Keeping global
    # service order roughly FIFO is what holds total network time down.
    earliest = min(b.departure_min for b in state.scenario.buses)
    return -float(cand.bus.departure_min - earliest)
