# ============================================================
# HEARTBEAT SNIPPET — add this to anpr.py
# ============================================================
#
# This does NOT replace anything in your existing anpr.py — it's a small
# addition so the Flask dashboard can tell whether anpr.py is running.
#
# STEP 1 — Add this import near the top of anpr.py (with your other imports):

from datetime import datetime

# STEP 2 — Add this function near your other helper functions (after DB
# connection is set up, wherever makes sense in your existing file structure):

def update_heartbeat(conn, state):
    """Updates the system_status table so the dashboard knows ANPR is alive."""
    try:
        conn.execute(
            "UPDATE system_status SET last_heartbeat = ?, anpr_state = ? WHERE id = 1",
            (datetime.now().isoformat(), state)
        )
        conn.commit()
    except Exception as e:
        print(f"[Heartbeat] Failed to update: {e}")

# STEP 3 — Call update_heartbeat() at key points in your main loop.
# Use whatever state strings make sense for your existing LCD logic, e.g.:
#
#   At the top of your main while loop, when idle / waiting for motion:
#       update_heartbeat(conn, "idle")
#
#   When motion is detected and you start the YOLO/OCR pipeline:
#       update_heartbeat(conn, "scanning")
#
#   When gate opens for an authorized plate:
#       update_heartbeat(conn, "gate_open")
#
# The exact placement depends on your current loop structure — the key
# requirement is just that update_heartbeat() gets called at least once
# every few seconds during normal operation, since the dashboard treats
# anything older than 15 seconds as "offline".
#
# STEP 4 — On Ctrl+C / clean shutdown (if anpr.py has a shutdown handler),
# optionally mark itself offline immediately rather than waiting for timeout:
#
#   update_heartbeat(conn, "offline")
#
# ============================================================
