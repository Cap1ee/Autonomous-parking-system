"""slot_manager.py - the slot state machine for KDU Smart Park.

Lives in ~/smartparking next to anpr.py. Both anpr.py (entry gate) and
sensor_bridge.py (slot sensors) import it. All state is kept in the SQLite
database, so the two programs always see the same slots.

Slot states (parking_slots.state):
    free      no car and no reservation
    reserved  a plate was granted this slot; the car is on its way
    occupied  the slot's IR sensor confirmed a car

Dean-only slots are not a fourth state: a slot with reserved_for set stays
"free" until a dean is granted it, but is never offered to an ordinary plate.

parking_slots.is_occupied stays 1 for reserved AND occupied slots, so the
existing dashboard keeps working unchanged.

Run setup_db.py (or migrate_db.py) once before first use.
"""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta

DB_PATH = os.path.expanduser("~/smartparking/database/parking.db")

# ---- tunable settings (scope section 4.6) ----------------------------------
RESERVATION_TIMEOUT_SEC = 180   # release a reserved slot if no car is confirmed
DEPARTING_EXPIRY_SEC = 600      # drop a departing plate that never reaches the exit
EVENT_KEEP_SEC = 3600           # old display events are deleted after this

# Which zones each faculty tries first, then overflows into.
ZONE_ORDER = {
    "Medicine":    ["A", "B", "C"],
    "Computing":   ["A", "B", "C"],
    "Engineering": ["C", "B", "A"],
}
DEFAULT_ZONE_ORDER = ["A", "B", "C"]    # any other faculty, e.g. Non-Academic


def preferred_zone(faculty):
    return ZONE_ORDER.get(faculty, DEFAULT_ZONE_ORDER)[0]


# ---- database helpers -------------------------------------------------------
def _now():
    return datetime.now().isoformat(timespec="milliseconds")


def _conn():
    con = sqlite3.connect(DB_PATH, timeout=15, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout = 15000")
    return con


@contextmanager
def _tx():
    """One write transaction. BEGIN IMMEDIATE so two programs never interleave."""
    con = _conn()
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
    except BaseException:
        con.execute("ROLLBACK")
        con.close()
        raise
    else:
        con.execute("COMMIT")
        con.close()


def _event(con, type_, slot=None, name=None, plate=None, from_slot=None, to_slot=None):
    con.execute(
        "INSERT INTO display_events (type, slot, name, plate, from_slot, to_slot, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (type_, slot, name, plate, from_slot, to_slot, _now()),
    )


def _alert(con, kind, slot=None, plate=None, message=""):
    con.execute(
        "INSERT INTO slot_alerts (kind, slot_id, plate, message, created_at) VALUES (?,?,?,?,?)",
        (kind, slot, plate, message, _now()),
    )
    print(f"[alert] {kind}  slot={slot}  plate={plate}  {message}", flush=True)


def _role_of(con, plate):
    row = con.execute("SELECT role FROM whitelist WHERE plate=?", (plate,)).fetchone()
    return row["role"] if row else None


# ---- entry: called by anpr.py -----------------------------------------------
def reserve_slot(plate, owner, role, faculty):
    """Pick a slot for a granted plate, mark it Reserved, write the display event.

    Returns (slot_id, zone), or (None, None) when no slot can be offered (FULL).
    Ordinary plates are never offered a dean-only slot. A dean gets their own
    slot if it is free; if it is taken, the dean goes to a normal free slot
    straight away and a dean_slot_occupied alert is raised."""
    with _tx() as con:
        # If plate already holds a reserved or occupied slot, return it instead of creating a duplicate
        existing = con.execute(
            "SELECT slot_id, zone FROM parking_slots WHERE plate=? AND state IN ('reserved', 'occupied')",
            (plate,)
        ).fetchone()
        if existing is not None:
            return existing["slot_id"], existing["zone"]

        slot = None

        if role and role.startswith("Dean"):
            own = con.execute(
                "SELECT slot_id, zone, state FROM parking_slots WHERE reserved_for=? LIMIT 1",
                (role,),
            ).fetchone()
            if own is not None:
                if own["state"] == "free":
                    slot = own
                else:
                    _alert(con, "dean_slot_occupied", own["slot_id"], plate,
                           f"{role} slot is taken; sent to a normal slot")

        if slot is None:
            for zone in ZONE_ORDER.get(faculty, DEFAULT_ZONE_ORDER):
                row = con.execute(
                    "SELECT slot_id, zone FROM parking_slots "
                    "WHERE zone=? AND state='free' AND reserved_for IS NULL "
                    "ORDER BY slot_id LIMIT 1",
                    (zone,),
                ).fetchone()
                if row is not None:
                    slot = row
                    break

        if slot is None:
            return None, None

        con.execute(
            "UPDATE parking_slots SET state='reserved', is_occupied=1, plate=?, faculty=?, "
            "reserved_at=?, confidence=NULL WHERE slot_id=?",
            (plate, faculty, _now(), slot["slot_id"]),
        )
        _event(con, "entry", slot=slot["slot_id"], name=owner, plate=plate)
        return slot["slot_id"], slot["zone"]


def in_transit_count():
    """Cars granted a slot but not yet confirmed parked (for MAX_IN_TRANSIT)."""
    con = _conn()
    try:
        return con.execute("SELECT COUNT(*) FROM parking_slots WHERE state='reserved'").fetchone()[0]
    finally:
        con.close()


def display_event(type_, **fields):
    """Send a message to the 7-inch display (e.g. 'denied' or 'full')."""
    with _tx() as con:
        _event(con, type_, **fields)


# ---- sensors: called by sensor_bridge.py ------------------------------------
def sensor_changed(slot_id, occupied):
    """A slot sensor has held its state for the stable time."""
    with _tx() as con:
        row = con.execute("SELECT * FROM parking_slots WHERE slot_id=?", (slot_id,)).fetchone()
        if row is None:
            return
        state = row["state"]

        if occupied:
            if state == "occupied":
                return
            if state == "reserved":
                con.execute(
                    "UPDATE parking_slots SET state='occupied', confidence='confirmed' WHERE slot_id=?",
                    (slot_id,),
                )
                return
            _unexpected_car(con, row)
        else:
            if state == "occupied":
                _car_left(con, row)


def _unexpected_car(con, row):
    """A sensor reports a car in a slot nobody reserved."""
    slot_id, zone = row["slot_id"], row["zone"]
    pending = con.execute(
        "SELECT * FROM parking_slots WHERE state='reserved' AND slot_id != ? "
        "ORDER BY reserved_at LIMIT 1",
        (slot_id,),
    ).fetchone()

    if pending is None:
        con.execute(
            "UPDATE parking_slots SET state='occupied', is_occupied=1, plate='UNKNOWN', "
            "faculty=NULL, reserved_at=NULL, confidence=NULL WHERE slot_id=?",
            (slot_id,),
        )
        _alert(con, "unknown_vehicle", slot_id, None, "A car parked with no pending reservation")
        if row["reserved_for"]:
            _alert(con, "dean_slot_occupied", slot_id, None,
                   f"Unknown car in the {row['reserved_for']} slot")
        return

    plate = pending["plate"]
    con.execute(
        "UPDATE parking_slots SET state='occupied', is_occupied=1, plate=?, faculty=?, "
        "reserved_at=NULL, confidence='inferred' WHERE slot_id=?",
        (plate, pending["faculty"], slot_id),
    )
    con.execute(
        "UPDATE parking_slots SET state='free', is_occupied=0, plate=NULL, faculty=NULL, "
        "reserved_at=NULL, confidence=NULL WHERE slot_id=?",
        (pending["slot_id"],),
    )
    _alert(con, "wrong_slot", slot_id, plate,
           f"Assigned slot {pending['slot_id']}, parked in slot {slot_id}")
    if pending["zone"] != zone:
        _alert(con, "wrong_zone", slot_id, plate,
               f"Assigned zone {pending['zone']}, parked in zone {zone}")
    if row["reserved_for"] and _role_of(con, plate) != row["reserved_for"]:
        _alert(con, "dean_slot_occupied", slot_id, plate,
               f"Car parked in the {row['reserved_for']} slot")
    _event(con, "correct", slot=slot_id, plate=plate,
           from_slot=pending["slot_id"], to_slot=slot_id)


def _car_left(con, row):
    """The slot sensor stayed clear: free the slot, add the plate to the departing list."""
    con.execute(
        "INSERT INTO departing (plate, slot_id, departed_at) VALUES (?,?,?)",
        (row["plate"] or "UNKNOWN", row["slot_id"], _now()),
    )
    con.execute(
        "UPDATE parking_slots SET state='free', is_occupied=0, plate=NULL, faculty=NULL, "
        "reserved_at=NULL, confidence=NULL WHERE slot_id=?",
        (row["slot_id"],),
    )
    _event(con, "exit", slot=row["slot_id"])


# ---- exit sensor ------------------------------------------------------------
def exit_triggered(force=True):
    """The exit IR sensor fired for one car. Logs an exit for the oldest departing plate.

    The exit gate opens on its own sensor, so this only decides WHO is logged as
    leaving. The slot sensor needs about 4 s to confirm that a car has left its
    slot, so a car in Zone A can reach the exit before its plate is on the list.

    force=False: if the departing list is empty, do nothing and return None; the
                 caller tries again for a few seconds.
    force=True:  if the list is still empty, log the exit as UNKNOWN and raise an
                 alert. Returns 'UNKNOWN' so a sensor glitch never matters to the gate.
    Returns the plate string that was logged."""
    with _tx() as con:
        row = con.execute("SELECT * FROM departing ORDER BY departed_at LIMIT 1").fetchone()
        if row is None:
            if not force:
                return None
            _alert(con, "exit_unknown", None, None,
                   "Exit sensor triggered with an empty departing list")
            plate, owner, faculty, slot = "UNKNOWN", "UNKNOWN", None, None
        else:
            con.execute("DELETE FROM departing WHERE id=?", (row["id"],))
            who = con.execute(
                "SELECT owner_name, faculty FROM whitelist WHERE plate=?", (row["plate"],)
            ).fetchone()
            plate, slot = row["plate"], row["slot_id"]
            owner = who["owner_name"] if who else "UNKNOWN"
            faculty = who["faculty"] if who else None
        con.execute(
            "INSERT INTO entry_log (plate, owner_name, faculty, action, slot_id, timestamp) "
            "VALUES (?,?,?,?,?,?)",
            (plate, owner, faculty, "exit", slot, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        return plate


# ---- gate commands: anpr.py asks, sensor_bridge.py delivers ------------------
# The servos live on the Zone C ESP32, and only sensor_bridge.py may open that
# USB port, so anpr.py leaves a request here and the bridge sends it.
def _ensure_gate_table(con):
    con.execute(
        "CREATE TABLE IF NOT EXISTS gate_commands ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, command TEXT NOT NULL, "
        "created_at TEXT NOT NULL, sent INTEGER NOT NULL DEFAULT 0)"   # 0 waiting, 1 delivered, 2 expired
    )


def request_gate(command="OPEN_ENTRY"):
    """Ask the Zone C board to open the entry gate (called by anpr.py)."""
    with _tx() as con:
        _ensure_gate_table(con)
        con.execute(
            "INSERT INTO gate_commands (command, created_at) VALUES (?,?)",
            (command, _now()),
        )


def pending_gate_commands():
    """Commands not delivered yet, oldest first, as (id, command, age_seconds)."""
    con = _conn()
    try:
        rows = con.execute(
            "SELECT id, command, created_at FROM gate_commands WHERE sent=0 ORDER BY id"
        ).fetchall()
    except sqlite3.OperationalError:       # table does not exist until the first request
        return []
    finally:
        con.close()
    now = datetime.now()
    out = []
    for r in rows:
        try:
            age = (now - datetime.fromisoformat(r["created_at"])).total_seconds()
        except ValueError:
            age = 0.0
        out.append((r["id"], r["command"], age))
    return out


def mark_gate_command(cmd_id, status):
    """status: 1 = delivered to the board, 2 = expired without being delivered."""
    with _tx() as con:
        con.execute("UPDATE gate_commands SET sent=? WHERE id=?", (status, cmd_id))
        if status == 2:
            row = con.execute("SELECT command FROM gate_commands WHERE id=?", (cmd_id,)).fetchone()
            if row and row["command"] == "OPEN_ENTRY":
                # Find the oldest pending reservation corresponding to the expired command
                expired = con.execute(
                    "SELECT slot_id, plate FROM parking_slots WHERE state='reserved' ORDER BY reserved_at ASC LIMIT 1"
                ).fetchone()
                if expired:
                    con.execute(
                        "UPDATE parking_slots SET state='free', is_occupied=0, plate=NULL, faculty=NULL, "
                        "reserved_at=NULL, confidence=NULL WHERE slot_id=?",
                        (expired["slot_id"],)
                    )
                    _alert(con, "gate_unreachable", expired["slot_id"], expired["plate"],
                           "Entry gate command dropped; slot reservation released immediately")


def raise_alert(kind, slot=None, plate=None, message=""):
    """Public wrapper so other programs can raise a slot_alerts row."""
    with _tx() as con:
        _alert(con, kind, slot, plate, message)


# ---- housekeeping and links -------------------------------------------------
_last_alive = 0.0


def sweep():
    """Call about once a second (the bridge's watchdog does).

    Releases reservations nobody confirmed (no-show alert), drops stale departing
    plates and old display events, and stamps the bridge as alive so the display
    can tell when the bridge stops."""
    global _last_alive
    now = datetime.now()
    fmt = lambda dt: dt.isoformat(timespec="milliseconds")
    cut_res = fmt(now - timedelta(seconds=RESERVATION_TIMEOUT_SEC))
    cut_dep = fmt(now - timedelta(seconds=DEPARTING_EXPIRY_SEC))
    cut_evt = fmt(now - timedelta(seconds=EVENT_KEEP_SEC))

    con = _conn()
    try:
        due = con.execute(
            "SELECT 1 FROM parking_slots WHERE state='reserved' AND reserved_at < ? "
            "UNION ALL SELECT 1 FROM departing WHERE departed_at < ? "
            "UNION ALL SELECT 1 FROM display_events WHERE created_at < ? LIMIT 1",
            (cut_res, cut_dep, cut_evt),
        ).fetchone()
    finally:
        con.close()

    if due:
        with _tx() as con:
            expired = con.execute(
                "SELECT slot_id, plate FROM parking_slots WHERE state='reserved' AND reserved_at < ?",
                (cut_res,),
            ).fetchall()
            for r in expired:
                con.execute(
                    "UPDATE parking_slots SET state='free', is_occupied=0, plate=NULL, faculty=NULL, "
                    "reserved_at=NULL, confidence=NULL WHERE slot_id=?",
                    (r["slot_id"],),
                )
                _alert(con, "no_show", r["slot_id"], r["plate"],
                       f"No car confirmed within {RESERVATION_TIMEOUT_SEC}s; slot released")
            con.execute("DELETE FROM departing WHERE departed_at < ?", (cut_dep,))
            con.execute("DELETE FROM display_events WHERE created_at < ?", (cut_evt,))

    if now.timestamp() - _last_alive >= 5:
        _last_alive = now.timestamp()
        set_link("_bridge", True)


def set_link(zone, online):
    """Record a zone link going ONLINE/OFFLINE. '_bridge' is the bridge's own heartbeat."""
    with _tx() as con:
        con.execute(
            "INSERT INTO sensor_links (zone, online, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(zone) DO UPDATE SET online=excluded.online, updated_at=excluded.updated_at",
            (zone, 1 if online else 0, _now()),
        )
