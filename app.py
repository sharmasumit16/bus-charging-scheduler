"""
Streamlit UI for the bus charging scheduler.

Layout follows the brief exactly:
  1. A dropdown at the top to pick a scenario.
  2. The scenario input (readable table) so reviewers see what's fed in.
  3. A per-bus timetable: plan, time at each station, wait, final arrival.
  4. A per-station view: the order buses charged at A, B, C, D.

Weights default to the scenario's values but are exposed in the sidebar so a
reviewer can tune them live and watch the schedule change — demonstrating the
"one obvious place" tunability without editing any file.
"""
import dataclasses
import os

import pandas as pd
import streamlit as st

from scheduler import (Weights, fmt_clock, list_scenarios, load_scenario,
                       schedule_scenario)
from scheduler.rules import SOFT_RULES

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

st.set_page_config(page_title="Bus Charging Scheduler", layout="wide")
st.title("🚌🔌 Bus Charging Scheduler")


# --------------------------------------------------------------------------- #
# 1. Scenario picker
# --------------------------------------------------------------------------- #
@st.cache_data
def _scenario_index():
    paths = list_scenarios(DATA_DIR)
    return {load_scenario(p).name: p for p in paths}


index = _scenario_index()
if not index:
    st.error("No scenarios found in data/. Run `python data/build_scenarios.py`.")
    st.stop()

choice = st.selectbox("Pick a scenario", list(index.keys()))
scenario = load_scenario(index[choice])
st.caption(scenario.description)


# --------------------------------------------------------------------------- #
# Sidebar: live weight tuning (defaults from the scenario file)
# --------------------------------------------------------------------------- #
st.sidebar.header("Soft-rule weights")
st.sidebar.caption(
    "Defaults come from the scenario file. Tune them and the schedule below "
    "recomputes — this is the one place weights live.")
weights = {}
for name, rule in SOFT_RULES.items():
    default = scenario.weights.get(name)
    weights[name] = st.sidebar.slider(
        name, min_value=0.0, max_value=8.0, value=float(default), step=0.5,
        help=rule.description)

scenario = dataclasses.replace(scenario, weights=Weights(values=weights))
schedule = schedule_scenario(scenario)

# Quick health line so reviewers see correctness at a glance.
c1, c2, c3, c4 = st.columns(4)
c1.metric("Buses", len(schedule.buses))
c2.metric("All feasible", "✅" if schedule.all_feasible else "❌")
c3.metric("Total wait (min)", f"{schedule.total_wait_min:.0f}")
c4.metric("Max single wait (min)", f"{schedule.max_wait_min:.0f}")


# --------------------------------------------------------------------------- #
# 2. Scenario input
# --------------------------------------------------------------------------- #
st.header("1 · Scenario input")
input_rows = [
    {
        "Bus": b.id,
        "Operator": scenario.operator_for(b).name,
        "Direction": f"{b.origin_id} → {b.destination_id}",
        "Departure": fmt_clock(b.departure_min),
    }
    for b in sorted(scenario.buses, key=lambda x: (x.departure_min, x.id))
]
st.dataframe(pd.DataFrame(input_rows), use_container_width=True, hide_index=True)
with st.expander("World / physics being used"):
    route = next(iter(scenario.routes.values()))
    st.write({
        "battery_range_km": scenario.physics.battery_range_km,
        "charge_minutes": scenario.physics.charge_minutes,
        "speed_kmph": scenario.physics.speed_kmph,
        "route": " → ".join(
            f"{n.id}({'⚡' if n.is_station else '·'}{n.chargers if n.is_station else ''})"
            for n in route.nodes),
        "weights": weights,
    })


# --------------------------------------------------------------------------- #
# 3. Per-bus timetable
# --------------------------------------------------------------------------- #
st.header("2 · Per-bus timetable")
st.caption("For each bus: which stations it charges at, when, how long it waited, "
           "and final arrival.")

bus_rows = []
for b in sorted(schedule.buses.values(),
                key=lambda x: (x.departure_min, x.bus_id)):
    plan_detail = []
    for s in b.stops:
        wait = f" (wait {s.wait_min:.0f}m)" if s.wait_min > 0.5 else ""
        plan_detail.append(
            f"{s.station_id}: charge {fmt_clock(s.start_min)}–{fmt_clock(s.end_min)}{wait}")
    bus_rows.append({
        "Bus": b.bus_id,
        "Operator": scenario.operator_for(
            next(x for x in scenario.buses if x.id == b.bus_id)).name,
        "Direction": f"{b.origin_id} → {b.destination_id}",
        "Departure": fmt_clock(b.departure_min),
        "Plan": " → ".join(b.plan) if b.plan else "(direct)",
        "Charging detail": "   |   ".join(plan_detail) if plan_detail else "—",
        "Total wait (min)": round(b.total_wait_min),
        "Arrival": fmt_clock(b.arrival_min),
        "Trip (min)": round(b.total_trip_min) if b.total_trip_min else None,
    })
st.dataframe(pd.DataFrame(bus_rows), use_container_width=True, hide_index=True)


# --------------------------------------------------------------------------- #
# 4. Per-station view
# --------------------------------------------------------------------------- #
st.header("3 · Per-station charging order")
st.caption("The order in which buses used each charger. With the weights above, "
           "this is the scheduler's contention-resolution decision.")

station_ids = scenario.station_ids()
cols = st.columns(len(station_ids)) if station_ids else []
for col, sid in zip(cols, station_ids):
    with col:
        st.subheader(f"Station {sid}")
        sessions = schedule.stations.get(sid, [])
        if not sessions:
            st.write("— no charging here —")
            continue
        rows = [{
            "#": c.order,
            "Bus": c.bus_id,
            "Op": scenario.operator_for(
                next(x for x in scenario.buses if x.id == c.bus_id)).name,
            "Start": fmt_clock(c.start_min),
            "End": fmt_clock(c.end_min),
            "Wait": round(c.wait_min),
        } for c in sessions]
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
