"""
Encode the 5 assignment scenarios into our JSON data format.

Run from the repo root:  python data/build_scenarios.py

This is the *encoder* — it turns the human-readable departure tables from the
brief into scenario files the scheduler reads. It also doubles as the tool for
the live round ("here's a fresh schedule, encode it"): add a list and call
`write_scenario`. Each scenario only spells out what makes it distinct (name,
weights, buses) and references the shared world.default.json for route/physics/
operators.
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))

# Direction shorthand -> (origin, destination)
DIRS = {
    "BK": ("Bengaluru", "Kochi"),
    "KB": ("Kochi", "Bengaluru"),
}


def hhmm(minutes_from_19: int) -> str:
    """Helper: minutes after 19:00 -> 'HH:MM' (with +1d rollover)."""
    total = 19 * 60 + minutes_from_19
    day, rem = divmod(total, 24 * 60)
    hh, mm = divmod(rem, 60)
    s = f"{hh:02d}:{mm:02d}"
    return s if day == 0 else f"{s}+{day}d"


def bus(idx: int, direction: str, operator: str, offset_min: int) -> dict:
    origin, dest = DIRS[direction]
    return {
        "id": f"bus-{direction}-{idx:02d}",
        "operator": operator,
        "origin": origin,
        "destination": dest,
        "departure": hhmm(offset_min),
    }


def write_scenario(filename: str, sid: str, name: str, description: str,
                   buses: list, weights: dict | None = None) -> None:
    doc = {
        "id": sid,
        "name": name,
        "description": description,
        "world": "world.default.json",
        "buses": buses,
    }
    if weights:
        doc["weights"] = weights
    with open(os.path.join(HERE, filename), "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2)
        f.write("\n")
    print(f"wrote {filename}: {len(buses)} buses")


# Operator cadence patterns used by the brief.
BK_OPS = ["kpn", "freshbus", "flixbus"]          # repeats
KB_OPS = ["freshbus", "flixbus", "kpn"]          # repeats


def cyc(pattern, n):
    return [pattern[i % len(pattern)] for i in range(n)]


# --------------------------------------------------------------------------- #
# Scenario 1 — Even spacing (15 min, both directions, 10 + 10)
# --------------------------------------------------------------------------- #
s1 = []
for i in range(10):
    s1.append(bus(i + 1, "BK", cyc(BK_OPS, 10)[i], 15 * i))
for i in range(10):
    s1.append(bus(i + 1, "KB", cyc(KB_OPS, 10)[i], 15 * i))
write_scenario("scenario_1.json", "scenario_1", "Scenario 1 — Even spacing",
               "Buses depart every 15 minutes in each direction starting 19:00. "
               "Baseline case.", s1)

# --------------------------------------------------------------------------- #
# Scenario 2 — Bunched start (every 8 min for first 7, then spaced)
# --------------------------------------------------------------------------- #
# offsets: 0,8,16,24,32,40,48, then 63,78,93  (i.e. 20:03,20:18,20:33)
BUNCH = [0, 8, 16, 24, 32, 40, 48, 63, 78, 93]
s2 = []
for i in range(10):
    s2.append(bus(i + 1, "BK", cyc(BK_OPS, 10)[i], BUNCH[i]))
for i in range(10):
    s2.append(bus(i + 1, "KB", cyc(KB_OPS, 10)[i], BUNCH[i]))
write_scenario("scenario_2.json", "scenario_2", "Scenario 2 — Bunched start",
               "Both directions depart in a tight cluster (every 8 min) over the "
               "first 50 minutes, then space out. Heavy early contention.", s2)

# --------------------------------------------------------------------------- #
# Scenario 3 — Asymmetric load (10 BK @15min, only 4 KB)
# --------------------------------------------------------------------------- #
s3 = []
for i in range(10):
    s3.append(bus(i + 1, "BK", cyc(BK_OPS, 10)[i], 15 * i))
kb3 = [("freshbus", 0), ("flixbus", 35), ("kpn", 70), ("freshbus", 105)]
for i, (op, off) in enumerate(kb3):
    s3.append(bus(i + 1, "KB", op, off))
write_scenario("scenario_3.json", "scenario_3", "Scenario 3 — Asymmetric load",
               "10 buses Bengaluru→Kochi (15 min spacing), only 4 "
               "Kochi→Bengaluru. Tests uneven traffic across directions.", s3)

# --------------------------------------------------------------------------- #
# Scenario 4 — Operator-heavy (KPN = 8 of 10 BK); operator weight = 2.0
# --------------------------------------------------------------------------- #
bk4_ops = ["kpn"] * 8 + ["freshbus", "flixbus"]
s4 = []
for i in range(10):
    s4.append(bus(i + 1, "BK", bk4_ops[i], 15 * i))
for i in range(10):
    s4.append(bus(i + 1, "KB", cyc(KB_OPS, 10)[i], 15 * i))
write_scenario("scenario_4.json", "scenario_4", "Scenario 4 — Operator-heavy",
               "KPN dominates the Bengaluru→Kochi fleet (8 of 10). Tuning the "
               "operator weight up vs down should visibly change the schedule.",
               s4, weights={"individual": 1.0, "operator": 2.0, "overall": 1.0})

# --------------------------------------------------------------------------- #
# Scenario 5 — Worst case convergence (all 20 within 72 min, every 8 min)
# --------------------------------------------------------------------------- #
s5 = []
for i in range(10):
    s5.append(bus(i + 1, "BK", cyc(BK_OPS, 10)[i], 8 * i))
for i in range(10):
    s5.append(bus(i + 1, "KB", cyc(KB_OPS, 10)[i], 8 * i))
write_scenario("scenario_5.json", "scenario_5", "Scenario 5 — Worst case convergence",
               "All 20 buses dispatched within a 72-minute window (every 8 min) "
               "from both ends. They collide at the inner stations. Max contention.",
               s5)
