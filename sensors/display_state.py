"""Shared display state.

sensor_bridge.py calls set_slot() and set_link(); live_display.py reads the
JSON file this module writes and serves it to display.html at /api/display.
Copy this file next to sensor_bridge.py (the home folder).
"""
import json
import os
import tempfile

STATE_FILE = os.path.expanduser("~/smartparking/display/state.json")
N_SLOTS = 9
DEAN_SLOTS = {1, 7}      # held for the deans while empty
MAX_EVENTS = 50


def _fresh():
    return {
        "slots": {str(i): "held" if i in DEAN_SLOTS else "free" for i in range(1, N_SLOTS + 1)},
        "events": [],
        "links": {},
        "last_id": 0,
    }


def _load():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return _fresh()


def _save(state):
    folder = os.path.dirname(STATE_FILE)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder)
    with os.fdopen(fd, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)   # atomic, so the reader never sees half a file


def set_slot(slot, occupied):
    """Call when a slot sensor has settled. slot is 1 to 9, occupied is True/False."""
    state = _load()
    key = str(slot)
    prev = state["slots"].get(key, "free")
    if occupied:
        state["slots"][key] = "occupied"
    elif prev == "occupied":
        # car left: free the slot and tell the display
        state["slots"][key] = "held" if slot in DEAN_SLOTS else "free"
        state["last_id"] += 1
        state["events"].append({"id": state["last_id"], "type": "exit", "slot": slot})
        state["events"] = state["events"][-MAX_EVENTS:]
    # a reserved slot that reads clear stays reserved (the car is still on its way)
    _save(state)


def set_link(zone, online):
    """Call when a zone board goes ONLINE or OFFLINE. zone is 'A', 'B' or 'C'."""
    state = _load()
    state["links"][zone] = bool(online)
    _save(state)
