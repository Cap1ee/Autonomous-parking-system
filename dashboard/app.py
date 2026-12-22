"""
KDU SmartPark — Flask Dashboard
Run with: python3 app.py
Access from any device on the LAN at: http://<PI_IP>:5000
"""

from flask import Flask, render_template, jsonify, request, send_file, abort
import sqlite3
import os
from datetime import datetime

app = Flask(__name__)

# Primary database path with flexible fallbacks for development/testing
DEFAULT_DB_PATH = os.path.expanduser("~/smartparking/database/parking.db")
DB_PATH = os.environ.get("DB_PATH", DEFAULT_DB_PATH)
if not os.path.exists(DB_PATH):
    local_alt = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "database", "parking.db"))
    if os.path.exists(local_alt):
        DB_PATH = local_alt

# Capture paths: anpr.py saves to ~/smartparking/dashboard/static/capture.jpg
DASHBOARD_STATIC = os.path.join(os.path.dirname(__file__), "static")
CAPTURE_CANDIDATES = [
    os.path.expanduser("~/smartparking/dashboard/static/capture.jpg"),
    os.path.join(DASHBOARD_STATIC, "capture.jpg"),
    os.path.expanduser("~/smartparking/static/capture.jpg"),
]

PLATE_CROP_CANDIDATES = [
    os.path.expanduser("~/smartparking/dashboard/static/plate_crop.jpg"),
    os.path.join(DASHBOARD_STATIC, "plate_crop.jpg"),
    os.path.expanduser("~/smartparking/static/plate_crop.jpg"),
]

HEARTBEAT_TIMEOUT_SEC = 15

FACULTIES = ["Medicine", "Computing", "Engineering", "Non-Academic"]

FACULTY_MAP = {
    "computing": "Computing",
    "faculty of computing": "Computing",
    "foc": "Computing",
    "engineering": "Engineering",
    "faculty of engineering": "Engineering",
    "foe": "Engineering",
    "medicine": "Medicine",
    "faculty of medicine": "Medicine",
    "fom": "Medicine",
    "non-academic": "Non-Academic",
    "nonacademic": "Non-Academic",
    "non academic": "Non-Academic",
}


def get_db():
    """Opens a new DB connection with row access by column name."""
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


def get_newest_file(candidates):
    """Returns the newest existing file path from candidates list."""
    existing = [(p, os.path.getmtime(p)) for p in candidates if os.path.exists(p)]
    if not existing:
        return None
    existing.sort(key=lambda x: x[1], reverse=True)
    return existing[0][0]


# ----------------------------------------------------------------
# Static media routes: serve latest camera capture and crop
# ----------------------------------------------------------------

@app.route("/capture.jpg")
def serve_capture():
    path = get_newest_file(CAPTURE_CANDIDATES)
    if path and os.path.exists(path):
        return send_file(path, mimetype="image/jpeg", max_age=0)
    abort(404)


@app.route("/plate_crop.jpg")
def serve_plate_crop():
    path = get_newest_file(PLATE_CROP_CANDIDATES)
    if path and os.path.exists(path):
        return send_file(path, mimetype="image/jpeg", max_age=0)
    abort(404)


# ----------------------------------------------------------------
# Page routes
# ----------------------------------------------------------------

@app.route("/")
def dashboard():
    return render_template("dashboard.html")


@app.route("/whitelist")
def whitelist_page():
    return render_template("whitelist.html", faculties=FACULTIES)


@app.route("/display")
def display_page():
    display_candidates = [
        os.path.expanduser("~/smartparking/display/display.html"),
        os.path.join(os.path.dirname(__file__), "templates", "display.html"),
        os.path.join(os.path.dirname(__file__), "display.html"),
        os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "display", "display.html")),
    ]
    for path in display_candidates:
        if os.path.exists(path):
            return send_file(path, mimetype="text/html")
    return "<h3>KDU SmartPark — Display page not found on disk.</h3>", 404


# ----------------------------------------------------------------
# API: status (slots + log + capture + heartbeat + sensor links + alerts)
# ----------------------------------------------------------------

@app.route("/api/status")
def api_status():
    conn = get_db()
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

        slots = []
        if "parking_slots" in tables:
            slots = conn.execute("SELECT * FROM parking_slots ORDER BY slot_id").fetchall()

        log = []
        if "entry_log" in tables:
            log = conn.execute(
                "SELECT plate, owner_name, faculty, action, slot_id, timestamp "
                "FROM entry_log ORDER BY id DESC LIMIT 15"
            ).fetchall()

        heartbeat_row = None
        if "system_status" in tables:
            heartbeat_row = conn.execute(
                "SELECT last_heartbeat, anpr_state FROM system_status WHERE id = 1"
            ).fetchone()

        sensor_links = {}
        bridge_online = False
        if "sensor_links" in tables:
            now_ts = datetime.now()
            for r in conn.execute("SELECT zone, online, updated_at FROM sensor_links").fetchall():
                z = r["zone"]
                up_at = r["updated_at"]
                is_on = bool(r["online"])
                age = 999.0
                if up_at:
                    try:
                        age = (now_ts - datetime.fromisoformat(up_at)).total_seconds()
                    except (ValueError, TypeError):
                        pass
                if z == "_bridge":
                    bridge_online = is_on and (age < 15.0)
                else:
                    sensor_links[z] = {
                        "online": is_on and (age < 15.0),
                        "updated_at": up_at,
                        "age_seconds": round(age, 1)
                    }

        alerts = []
        if "slot_alerts" in tables:
            alert_rows = conn.execute(
                "SELECT id, kind, slot_id, plate, message, created_at, acknowledged "
                "FROM slot_alerts WHERE acknowledged = 0 ORDER BY id DESC LIMIT 10"
            ).fetchall()
            alerts = [dict(a) for a in alert_rows]
    finally:
        conn.close()

    is_online = False
    anpr_state = "unknown"
    if heartbeat_row and heartbeat_row["last_heartbeat"]:
        anpr_state = heartbeat_row["anpr_state"] or "unknown"
        try:
            last_seen = datetime.fromisoformat(heartbeat_row["last_heartbeat"])
            elapsed = (datetime.now() - last_seen).total_seconds()
            is_online = elapsed < HEARTBEAT_TIMEOUT_SEC
        except (ValueError, TypeError):
            is_online = False

    capture_mtime = None
    for path in CAPTURE_CANDIDATES:
        if os.path.exists(path):
            mtime = int(os.path.getmtime(path))
            if capture_mtime is None or mtime > capture_mtime:
                capture_mtime = mtime

    return jsonify({
        "slots": [dict(s) for s in slots],
        "log": [dict(l) for l in log],
        "anpr_online": is_online,
        "anpr_state": anpr_state,
        "capture_timestamp": capture_mtime,
        "sensor_links": sensor_links,
        "bridge_online": bridge_online,
        "alerts": alerts,
    })


# ----------------------------------------------------------------
# API: live display events (for 7-inch display: entry, correct, exit, denied, full)
# ----------------------------------------------------------------

@app.route("/api/display")
def api_display():
    conn = get_db()
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}

        # 1. Slot map (1 to 9): 'held' for empty dean slots (1 and 7), else state ('free', 'reserved', 'occupied')
        slots_map = {str(i): "held" if i in (1, 7) else "free" for i in range(1, 10)}
        if "parking_slots" in tables:
            rows = conn.execute("SELECT slot_id, state, is_occupied, reserved_for FROM parking_slots ORDER BY slot_id").fetchall()
            for r in rows:
                sid = str(r["slot_id"])
                st = r["state"] if "state" in r.keys() and r["state"] else ("occupied" if r["is_occupied"] else "free")
                if sid in ("1", "7") and st == "free":
                    slots_map[sid] = "held"
                else:
                    slots_map[sid] = st

        # 2. Events query: filter on since
        since = request.args.get("since", type=int)
        events = []
        last_id = 0
        if "display_events" in tables:
            max_row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM display_events").fetchone()
            last_id = max_row[0] if max_row else 0

            # If since is None, do not replay historical events on initial load/refresh
            if since is not None:
                ev_rows = conn.execute(
                    "SELECT id, type, slot, name, plate, from_slot, to_slot, created_at "
                    "FROM display_events WHERE id > ? ORDER BY id ASC",
                    (since,)
                ).fetchall()
                for r in ev_rows:
                    e = {
                        "id": r["id"],
                        "type": r["type"],
                        "slot": r["slot"],
                        "name": r["name"],
                        "plate": r["plate"],
                        "from": r["from_slot"],
                        "to": r["to_slot"],
                        "from_slot": r["from_slot"],
                        "to_slot": r["to_slot"],
                        "created_at": r["created_at"],
                    }
                    events.append(e)

        # 3. Check if sensors/bridge are online: all three zones (A, B, C) and _bridge must be online
        sensors_online = False
        if "sensor_links" in tables:
            now_ts = datetime.now()
            link_rows = conn.execute("SELECT zone, online, updated_at FROM sensor_links").fetchall()
            status_by_zone = {}
            for r in link_rows:
                z = r["zone"]
                up_at = r["updated_at"]
                is_on = bool(r["online"])
                age = 999.0
                if up_at:
                    try:
                        age = (now_ts - datetime.fromisoformat(up_at)).total_seconds()
                    except (ValueError, TypeError):
                        pass
                status_by_zone[z] = is_on and (age < 15.0)

            expected = {"_bridge", "A", "B", "C"}
            if expected.issubset(status_by_zone.keys()) and all(status_by_zone[k] for k in expected):
                sensors_online = True

        return jsonify(
            slots=slots_map,
            events=events,
            last_id=last_id,
            sensors_online=sensors_online
        )
    finally:
        conn.close()


# ----------------------------------------------------------------
# API: manually free a slot
# ----------------------------------------------------------------

@app.route("/api/slots/<int:slot_id>/free", methods=["POST"])
def api_free_slot(slot_id):
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        slot = conn.execute(
            "SELECT * FROM parking_slots WHERE slot_id = ?", (slot_id,)
        ).fetchone()

        if slot is None:
            conn.execute("ROLLBACK")
            return jsonify({"error": "Slot not found"}), 404

        is_occupied = bool(slot["is_occupied"])
        plate = slot["plate"]
        faculty = slot["faculty"]
        state = slot["state"] if "state" in slot.keys() else None

        if not is_occupied and not plate and (state is None or state == "free"):
            conn.execute("ROLLBACK")
            return jsonify({"error": "Slot is already free"}), 400

        cols = {r[1] for r in conn.execute("PRAGMA table_info(parking_slots)")}
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        now_iso = datetime.now().isoformat(timespec="milliseconds")

        updates = ["is_occupied = 0", "plate = NULL", "faculty = NULL"]
        if "state" in cols:
            updates.append("state = 'free'")
        if "reserved_at" in cols:
            updates.append("reserved_at = NULL")
        if "confidence" in cols:
            updates.append("confidence = NULL")

        conn.execute(
            f"UPDATE parking_slots SET {', '.join(updates)} WHERE slot_id = ?",
            (slot_id,)
        )

        # If a vehicle was occupying this slot, add it to departing list so exit gate recognizes it
        if is_occupied and plate and "departing" in tables:
            conn.execute(
                "INSERT INTO departing (plate, slot_id, departed_at) VALUES (?, ?, ?)",
                (plate, slot_id, now_iso)
            )

        # Log exit action
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "INSERT INTO entry_log (plate, owner_name, faculty, action, slot_id, timestamp) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (plate or "UNKNOWN", "Manual Override", faculty, "exit", slot_id, now_str)
        )

        # If display_events table exists, notify live displays wrapped in own try/except
        try:
            if "display_events" in tables:
                conn.execute(
                    "INSERT INTO display_events (type, slot, name, plate, from_slot, to_slot, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("exit", slot_id, None, plate or "UNKNOWN", None, None, now_iso)
                )
        except sqlite3.Error as e:
            print(f"[WARN] Failed to insert exit event into display_events: {e}")

        conn.commit()
        return jsonify({"success": True, "slot_id": slot_id})
    except sqlite3.OperationalError as e:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        msg = str(e).lower()
        if "locked" in msg or "busy" in msg:
            return jsonify({"error": "Database busy, try again"}), 503
        return jsonify({"error": f"Database error: {e}"}), 500
    except Exception as e:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


# ----------------------------------------------------------------
# API: alert acknowledgement
# ----------------------------------------------------------------

@app.route("/api/alerts/<int:alert_id>/ack", methods=["POST"])
def api_ack_alert(alert_id):
    conn = get_db()
    try:
        cur = conn.execute("UPDATE slot_alerts SET acknowledged = 1 WHERE id = ?", (alert_id,))
        conn.commit()
        if cur.rowcount == 0:
            return jsonify({"error": "Alert not found"}), 404
        return jsonify({"success": True, "alert_id": alert_id})
    finally:
        conn.close()


# ----------------------------------------------------------------
# API: whitelist management
# ----------------------------------------------------------------

@app.route("/api/whitelist", methods=["GET"])
def api_whitelist_list():
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT id, plate, owner_name, role, faculty, registered_at "
            "FROM whitelist ORDER BY registered_at DESC"
        ).fetchall()
        return jsonify([dict(r) for r in rows])
    finally:
        conn.close()


@app.route("/api/whitelist", methods=["POST"])
def api_whitelist_add():
    data = request.get_json(force=True)

    plate = (data.get("plate") or "").strip().upper()
    owner_name = (data.get("owner_name") or "").strip()
    role = (data.get("role") or "").strip()
    raw_faculty = (data.get("faculty") or "").strip()

    ROLE_MAP = {
        "dean foc": "Dean - FOC",
        "dean - foc": "Dean - FOC",
        "dean of foc": "Dean - FOC",
        "dean foe": "Dean - FOE",
        "dean - foe": "Dean - FOE",
        "dean of foe": "Dean - FOE",
    }
    role = ROLE_MAP.get(role.lower(), role)

    if not plate or not owner_name or not raw_faculty:
        return jsonify({"error": "Plate, owner name, and faculty are required"}), 400

    faculty = FACULTY_MAP.get(raw_faculty.lower(), raw_faculty)

    if faculty not in FACULTIES:
        return jsonify({"error": f"Faculty must be one of {FACULTIES}"}), 400

    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO whitelist (plate, owner_name, role, faculty, registered_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (plate, owner_name, role, faculty, datetime.now().isoformat())
        )
        conn.commit()
    except sqlite3.IntegrityError as e:
        msg = str(e)
        if "UNIQUE" in msg:
            return jsonify({"error": f"Plate {plate} is already registered"}), 409
        elif "CHECK" in msg:
            return jsonify({"error": "Invalid role or faculty value"}), 400
        else:
            return jsonify({"error": "Database constraint violation"}), 400
    finally:
        conn.close()

    return jsonify({"success": True})


@app.route("/api/whitelist/<int:entry_id>", methods=["DELETE"])
def api_whitelist_delete(entry_id):
    conn = get_db()
    try:
        cur = conn.execute("DELETE FROM whitelist WHERE id = ?", (entry_id,))
        conn.commit()
        if cur.rowcount == 0:
            return jsonify({"error": "Entry not found"}), 404
        return jsonify({"success": True})
    finally:
        conn.close()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
