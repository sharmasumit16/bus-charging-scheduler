# Architecture

> TL;DR — The world is **data**, the scheduler is **mechanism**, and the policy
> is a set of **pluggable rules** scored by **weights**. Growing the world is a
> data edit; changing what "good" means is a weight edit; adding a rule is one
> small function. The engine never changes for any of these.

---

## 1. Approach / framework, and why it fits

**Chosen approach: a priority-dispatch discrete-event simulation driven by a
pluggable, weighted rule registry.**

The problem has two coupled decisions:

1. **Charging plan** — which stations each bus uses (a routing/subset choice
   constrained by range).
2. **Charger sequencing** — when several buses want the same single charger,
   who goes first and who waits.

I solve (1) by enumerating the *feasible* plans per bus (range-legal station
subsets) and choosing one with a load-balancing heuristic, and (2) with an
event simulation where, every time a charger frees, the **rules** score each
waiting bus and the highest-priority one is dispatched. The weights in the
scenario decide what "highest" means.

### Why this and not a constraint solver (CP-SAT / MILP / Z3)?

I considered OR-Tools CP-SAT — this is, formally, a job-shop scheduling problem
with sequencing on unit-capacity machines, and CP-SAT is the textbook tool for a
*provably optimal* answer. I deliberately chose the simulation because the
assignment's stated priorities point away from a monolithic solver:

| Requirement in the brief | Simulation + rules | CP-SAT / MILP |
| --- | --- | --- |
| **Weights change constantly**, tuned from field data | Weights are coefficients in a scoring sum — change a number, re-run. | Re-tuning objective coefficients is fine, but the objective must be re-linearised for each new term. |
| **New rules added monthly** (priority buses, electricity price, driver shifts) | A rule is one function with a `@soft_rule` / `@hard_rule` decorator. The engine never changes. | Each new rule is new constraints/variables; non-linear "soft" preferences are awkward and the model often needs re-architecting. |
| **Explainability** — "why did this bus go first?" | Every decision is a transparent weighted sum we can print per bus (`rules.explain`). | A solver returns an assignment, not a human-legible reason. |
| **Always returns something sensible**, fast, on free hosting | O(events·rules) — milliseconds for 20 buses, scales to thousands; no native solver dependency to break on Streamlit Cloud. | Can be slow / time-out on large instances; needs the solver to install cleanly. |
| **Built to scale operationally**, not just to win a toy instance | Greedy dispatch degrades gracefully and stays interpretable as the fleet grows. | Optimal but brittle to operate and reason about. |

The honest trade-off: the simulation is a **heuristic**, so it does not
guarantee the globally optimal schedule. For this operational problem —
soft, shifting objectives; a stream of new rules; humans who must trust and
explain the output — *adaptability and explainability beat provable optimality*.
And critically, **the data model is solver-agnostic**: the same `Scenario`
objects could feed a CP-SAT backend later if provable optimality ever becomes
the goal. The choice of optimizer is decoupled from the choice of data
structure, which is the thing the brief says shapes everything.

### Module map

```
scheduler/
  domain.py    Input model: Physics, Node, Route, Operator, Bus, Weights, Scenario
  plans.py     Feasible charging-plan enumeration (the range hard-rule, made concrete)
  rules.py     Rule framework: @soft_rule / @hard_rule registries + priority()  ← policy lives here
  engine.py    Discrete-event simulation: pure mechanism, enforces structural hard rules
  results.py   Output model: ChargeStop, BusSchedule, StationCharge, Schedule
  loader.py    JSON → Scenario, with a shared-world reference + overrides
data/
  world.default.json   The shared world (route, physics, operators, default weights)
  scenario_1..5.json   The 5 scenarios (each: name, weights override, bus list)
  build_scenarios.py   The encoder that produced the 5 files (and encodes new ones)
app.py         Streamlit UI: scenario dropdown → input → per-bus → per-station
```

The dependency arrow points one way: `engine` and `app` depend on `rules`,
`plans`, `domain`, `results` — never the reverse. Policy (rules) and mechanism
(engine) are separable.

---

## 2. Data structure design

The central object is **`Scenario`** (`domain.py`) — a fully self-describing
situation:

```
Scenario
├── physics:    Physics        battery_range_km, charge_minutes, speed_kmph
├── routes:     {id: Route}     Route = ordered tuple of Node
│                                 Node = (id, distance_from_start_km, is_station, chargers)
├── operators:  {id: Operator}  Operator = (id, name, priority)
├── buses:      (Bus, ...)       Bus = (id, operator_id, route_id, origin_id,
│                                        destination_id, departure_min,
│                                        start_range_km?, attrs{})
└── weights:    Weights         a {rule_name: float} bag
```

Design decisions that matter, and the reasoning:

- **Distance is geometry, stored once per node as `distance_from_start_km`.**
  Segment lengths are *derived* (`distance_between`), never duplicated. Change a
  segment → change one number → every leg recomputes.
- **Stations are just nodes with `is_station=True` and a `chargers` count.**
  Endpoints are nodes with `is_station=False`. "4 stations, 1 charger each" is
  not special-cased anywhere — add a node, set `chargers: 3`, done.
- **Direction is `origin_id → destination_id`, not an enum.** The two directions
  in the brief are just two (origin, destination) pairs. The engine computes the
  travel direction from node indices, so a third endpoint or a mid-route origin
  needs no new code.
- **Time is integer minutes from a scenario epoch.** Exact arithmetic,
  direction-agnostic, trivially comparable. The UI formats to `HH:MM (+Nd)`.
- **`Weights` is a dict-backed bag with a default of 1.0** for unknown keys — so
  a newly added soft rule is *active by default* without editing any scenario.
- **`Bus.attrs` is an open dict.** Future per-bus fields (priority flag,
  passenger load, vehicle type, contracted SLA) ride here with **zero schema
  change**; a new rule reads `bus.attrs["..."]`.
- **Input and output are separate models** (`domain` vs `results`). A scenario
  describes the world; a `Schedule` describes the decision. The output captures
  exactly what the brief asks to display: per-bus plan + timeline + waits +
  arrival, and per-station ordered charge log.

The scenario files keep themselves small by **referencing a shared world**
(`"world": "world.default.json"`) and only spelling out what's distinct (name,
weights, buses). Inline keys are deep-merged on top, so a scenario can override
just one station's charger count without copying the whole world.

---

## 3. Anticipated changes — and how the design absorbs each *without code changes*

This is the section the brief weights most heavily, so it's exhaustive. For each
possible future ask: **what changes in data, and why no code moves.**

### A. Growing the current world (the brief explicitly hints at these)

| Future ask | What you edit | Why no code changes |
| --- | --- | --- |
| **More buses** (50, 500, 5000) | Add bus objects to the scenario | Engine iterates `scenario.buses`; nothing is sized to 20. |
| **More operators** (a 4th, 10th) | Add to `operators`, tag buses | Operators are a dict; `operator_for` even synthesises a default if a bus names an undeclared operator. |
| **Double the chargers at one station** | `"chargers": 2` on that node | A `_Station` holds a list of charger-free-times of length `chargers`; the dispatch loop already fills every free charger. |
| **Add a 5th station** (or remove one) | Add/remove a node with `is_station: true` | Plan enumeration and station resources are built from whatever nodes the route declares. |
| **Change a segment distance** | Edit one node's `distance_from_start_km` | All legs are derived from node distances. |
| **Change battery range / charge time / speed** | Edit `physics` | Physics is read on every leg/charge; nothing is hard-coded. |
| **A new route sharing the same stations** | Add a `Route`; if it reuses node ids, they share the charger | `routes` is a dict keyed by id; buses name their `route_id`; stations are keyed by node id across all routes, so two routes through "B" contend for the same charger automatically. |
| **Buses starting mid-route / partial charge** | Set `origin` to an interior node, set `start_range_km` | `origin_id`/`destination_id` are arbitrary nodes; the first leg honours `start_range_km`. |

### B. New optimization rules (the brief says these are coming monthly)

All of these are a single `@soft_rule` or `@hard_rule` function (see §5), plus
optionally a weight key. The engine is untouched.

| Future rule | Hard or soft | Where it reads from |
| --- | --- | --- |
| **Priority buses** (ambulance-feeder, VIP) | soft (boost) or hard (preempt) | `bus.attrs["priority"]` |
| **Time-of-day electricity cost** | soft (penalise charging in peak windows) | `cand.now_min` + a tariff table on the scenario |
| **Driver shift / hours-of-service limits** | hard (can't charge if it blows the shift) | `bus.attrs["shift_end"]` |
| **Per-operator SLA / contracted priority** | already supported | `Operator.priority` multiplier (live today in `operator_fairness`) |
| **Station maintenance window** | hard (no charging at S during [t0,t1]) | a maintenance list on the node/scenario |
| **Vehicle-type ↔ charger compatibility** | hard | `bus.attrs["vehicle_type"]` vs node attrs |
| **Minimum state-of-charge buffer** (don't arrive at 0 km) | hard (tighten the feasibility check) | `plans.py` budget term |
| **Fairness cap** (no bus waits > X min) | soft (steeply rising urgency) or hard | `cand.wait_so_far_min` |
| **Carbon / renewable-availability preference** | soft | scenario-level signal + `cand.now_min` |

### C. Changing what "good" means

| Future ask | What you edit |
| --- | --- |
| Re-tune the three weights from field data | the `weights` dict (scenario or sidebar) |
| Add a fourth objective | add a `@soft_rule`; its weight defaults to 1.0 |
| Make one objective dominate | raise its weight (e.g. `operator: 5.0`) |
| Turn an objective off | set its weight to `0.0` (rule stays registered, inert) |

### D. Output / integration changes

| Future ask | Why it's easy |
| --- | --- |
| Export schedules to CSV/JSON/an API | `Schedule` is plain dataclasses → `dataclasses.asdict` |
| A different UI (web, mobile, ops dashboard) | UI only consumes `Schedule`; the engine is headless and importable |
| Persist scenarios in a DB instead of files | only `loader.py` changes; it returns the same `Scenario` |
| Replace the heuristic with CP-SAT | swap `engine.schedule_scenario`; the data model and `Schedule` contract are unchanged |

**The harder version of the question** ("if I tell you something is different
tomorrow, what's the chance your code breaks?"): for anything in the lists above
— a different distance, an extra charger, a new operator, a new rule, a new
weight, a second route — the answer is *the code does not change at all*. The
places that *would* require code are genuinely new **mechanisms** (e.g.
modelling battery degradation as a function of temperature, or partial charging
to a chosen %), and even those are localized: physics/feasibility in `plans.py`,
or a new field on `ChargeStop`.

---

## 4. How to change a weight

Weights live in **one obvious place** — the scenario's `weights` block (and are
surfaced live in the sidebar). No code edit:

```jsonc
// data/scenario_4.json
{
  "name": "Scenario 4 — Operator-heavy",
  "weights": { "individual": 1.0, "operator": 2.0, "overall": 1.0 }
  // ...
}
```

In code, if you ever construct a scenario directly:

```python
import dataclasses
from scheduler import load_scenario, schedule_scenario, Weights

sc = load_scenario("data/scenario_4.json")
sc = dataclasses.replace(sc, weights=Weights({"individual": 1, "operator": 5, "overall": 1}))
schedule = schedule_scenario(sc)   # operator fairness now dominates
```

That single number is the *only* thing that changes — it flows into
`rules.priority()` as the coefficient on the matching rule's score.

---

## 5. How to add a new rule

Write one function and decorate it. The engine discovers it through the
registry; nothing else changes. Example — a **priority-bus** rule that lets a
bus flagged `attrs.priority` jump the queue:

```python
# scheduler/rules.py  (or any module imported before scheduling)
from scheduler.rules import soft_rule, Candidate, EngineState

@soft_rule("priority_bus", "Flagged priority buses get a large boost.")
def priority_bus(cand: Candidate, state: EngineState) -> float:
    return 1000.0 if cand.bus.attrs.get("priority") else 0.0
```

Then in any scenario, flag the bus and (optionally) set the weight:

```jsonc
{ "id": "bus-BK-03", "operator": "kpn", "origin": "Bengaluru",
  "destination": "Kochi", "departure": "19:30",
  "attrs": { "priority": true } },
// weights: { ..., "priority_bus": 1.0 }   // defaults to 1.0 if omitted
```

A **hard** rule (a constraint, not a preference) is just as small — e.g. a
maintenance window that forbids charging at a station during a time range:

```python
from scheduler.rules import hard_rule, Candidate, EngineState

@hard_rule("maintenance", "No charging at a station inside its maintenance window.")
def maintenance(cand: Candidate, state: EngineState) -> bool:
    windows = state.scenario.routes  # read a maintenance table you added to the scenario
    # return False to forbid this bus charging here now, True to allow
    return not _in_window(cand.station_id, cand.now_min)
```

The engine calls `passes_hard_rules()` to filter candidates and `priority()` to
rank them — both iterate *whatever is registered*. That's the whole extension
story. (`rules.explain()` also picks the new rule up automatically, so the UI's
per-decision justification stays complete.)

---

## 6. Assumptions

These are the gaps I filled. Each is a deliberate, defensible call:

1. **Speed = 60 km/h**, so 1 km = 1 minute of travel (the brief's example).
   It's a single physics value; change it in one place.
2. **Charging is to full, fixed 25 min** (per the brief). I model `depart_min`
   separately from `end_min` so a future dwell/rest time has somewhere to live.
3. **Plans use the minimum number of charges** (2 for a full trip), with a
   load-balancing tie-break across equivalent station choices. Fewer charges =
   faster trips and less charger demand. The enumerator *also* produces
   extra-stop plans, so a future congestion-aware selector can trade an extra
   stop for less waiting without new plumbing.
4. **Contention is resolved by greedy priority dispatch**, recomputed each time
   a charger frees, using live state (so a bus that already fell behind, or an
   operator that's accumulated delay, gains urgency). This is a heuristic, not a
   global optimum — an explicit trade in favour of speed, extensibility, and
   explainability (see §1).
5. **A bus waits at a station if its chosen plan needs that charger** — it does
   not dynamically re-route to a different station mid-trip to dodge a queue.
   Plans are chosen up front. Dynamic re-planning is a clean future extension
   (the feasible-plan set is already computed) but adds complexity I judged not
   worth it for the current scenarios.
6. **The three default soft rules** are simple, monotonic scores (lateness,
   operator-accrued-delay, departure seniority). They're intended to be *legible
   and tunable*, not finely calibrated — calibration is exactly what the brief
   says comes from field data via the weights.
7. **No re-charging at endpoints** — Bengaluru/Kochi are not scheduling
   stations (per the brief); buses leave full.
8. **One process, in-memory, deterministic.** Same input → same output (seeded
   only by stable tie-breaks, no randomness), which makes the schedule
   reproducible and testable.

## 7. What's done / not done / next

- **Done:** all 5 scenarios load and schedule; range and one-bus-per-charger
  hard rules hold (tested); weights demonstrably change schedules (tested);
  per-bus and per-station views; live weight tuning; data-only world growth.
- **Not done:** global optimality; dynamic mid-trip re-routing; partial
  charging; a CP-SAT backend.
- **Next:** (1) congestion-aware plan selection using the already-enumerated
  extra-stop plans; (2) a CP-SAT backend behind the same `Scenario`→`Schedule`
  contract for an "optimal" comparison mode; (3) CSV/API export of `Schedule`.
