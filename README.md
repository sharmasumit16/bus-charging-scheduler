# 🚌🔌 Bus Charging Scheduler

Schedules electric buses charging along a fixed route with shared single-charger
stations. Built with **Python + Streamlit**, one repo, one process.

Pick a scenario → see the input → see what the scheduler decided (per-bus
timetable and per-station charging order). Tune the soft-rule weights live in the
sidebar and watch the schedule change.

> **Approach:** a priority-dispatch discrete-event simulation driven by a
> pluggable, weighted rule registry. The world is data, the engine is mechanism,
> the policy is rules + weights. Full rationale and the foresight write-up are in
> [ARCHITECTURE.md](ARCHITECTURE.md).

---

## Run it locally

```bash
git clone <your-repo-url>
cd bus-charging-scheduler

python -m venv .venv && source .venv/bin/activate   # optional
pip install -r requirements.txt

streamlit run app.py
```

The app opens at `http://localhost:8501` with the scenario dropdown at the top.

### Run the scheduler without the UI

```python
from scheduler import load_scenario, schedule_scenario, fmt_clock

sc = load_scenario("data/scenario_1.json")
schedule = schedule_scenario(sc)
bus = schedule.buses["bus-BK-01"]
print(bus.plan, fmt_clock(bus.arrival_min), bus.total_wait_min)
```

### Run the tests

```bash
python tests/test_scheduler.py        # plain runner, no deps
# or, if you have pytest:
python -m pytest -q
```

Tests cover: range rule, ≥2 charges per full trip, no charger overlap, fixed
charge time, route-order visits, determinism, and weights-change-the-schedule.

---

## How to change a weight

Weights are the **one obvious place** the optimization policy is tuned — the
`weights` block of a scenario file:

```jsonc
// data/scenario_4.json
"weights": { "individual": 1.0, "operator": 2.0, "overall": 1.0 }
```

- `individual` — how hard to avoid any one bus waiting too long
- `operator` — how hard to keep each operator's fleet running smoothly
- `overall` — how hard to keep total network time low

Set a weight to `0.0` to disable that objective; raise it to make it dominate.
You can also drag the sliders in the app sidebar to tune them live. Any new soft
rule's weight defaults to `1.0` if you don't list it.

---

## How to add a new rule

Write one decorated function — the engine never changes. Example: priority buses
jump the queue.

```python
# scheduler/rules.py
from scheduler.rules import soft_rule, Candidate, EngineState

@soft_rule("priority_bus", "Flagged priority buses get a large boost.")
def priority_bus(cand: Candidate, state: EngineState) -> float:
    return 1000.0 if cand.bus.attrs.get("priority") else 0.0
```

Then flag a bus in any scenario:

```jsonc
{ "id": "bus-BK-03", "operator": "kpn", "origin": "Bengaluru",
  "destination": "Kochi", "departure": "19:30",
  "attrs": { "priority": true } }
```

A **hard** rule (a constraint instead of a preference) uses `@hard_rule` and
returns `True`/`False`. See [ARCHITECTURE.md §5](ARCHITECTURE.md) for both, and
§3 for the full list of changes the data model absorbs with no code edits at all
(more stations, more chargers, new operators, new routes, changed distances …).

---

## Encode a new scenario

Scenarios are JSON. Each references the shared `data/world.default.json` and
lists its buses (and any weight overrides):

```jsonc
{
  "id": "scenario_6",
  "name": "Scenario 6 — My case",
  "world": "world.default.json",
  "weights": { "individual": 1.0, "operator": 1.0, "overall": 1.0 },
  "buses": [
    { "id": "bus-BK-01", "operator": "kpn",
      "origin": "Bengaluru", "destination": "Kochi", "departure": "19:00" }
  ]
}
```

`data/build_scenarios.py` is the encoder that generated the 5 shipped scenarios
— `python data/build_scenarios.py` rebuilds them, and it's the quickest way to
encode a fresh departure table.

---

## Deploy to Streamlit Community Cloud

1. Push this repo to GitHub (public).
2. Go to <https://share.streamlit.io>, "New app", point it at your repo and
   `app.py`. It reads `requirements.txt` and installs automatically.
3. Share the resulting public URL.

---

## Repo layout

```
app.py                  Streamlit UI (dropdown → input → per-bus → per-station)
requirements.txt
scheduler/
  domain.py             Input model (Physics, Route/Node, Operator, Bus, Scenario, Weights)
  plans.py              Feasible charging-plan enumeration (range rule)
  rules.py              Pluggable @soft_rule / @hard_rule registry + priority()
  engine.py             Discrete-event simulation (mechanism)
  results.py            Output model (BusSchedule, StationCharge, Schedule)
  loader.py             JSON → Scenario
data/
  world.default.json    Shared world
  scenario_1..5.json    The 5 scenarios
  build_scenarios.py    Scenario encoder
tests/
  test_scheduler.py
ARCHITECTURE.md         Approach, data model, foresight, how-to-extend, assumptions
```
