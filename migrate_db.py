"""migrate_db.py - one-time database update for the 9-slot, sensor-driven build.

Run once from ~/smartparking:   python3 migrate_db.py
Safe to run again. It first saves a backup copy next to parking.db.

What it does:
  * parking_slots gets state, reserved_at and confidence columns
  * the lot becomes 3 zones x 3 slots: A = 1-3, B = 4-6, C = 7-9 (slot 9 is added)
  * slots 1 and 7 stay held for the deans (reserved_for = 'Dean - FOC' / 'Dean - FOE')
  * new tables: display_events, slot_alerts, departing, sensor_links
"""
import os
import sqlite3
import sys
from datetime import datetime

DB_PATH = os.path.expanduser("~/smartparking/database/parking.db")


def main():
    if not os.path.exists(DB_PATH):
        sys.exit(f"Database not found: {DB_PATH}")

    # backup first (the backup API is safe even while other programs use the DB)
    bak = DB_PATH + ".bak-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    src = sqlite3.connect(DB_PATH)
    dst = sqlite3.connect(bak)
    src.backup(dst)
    dst.close()
    src.close()
    print(f"Backup saved: {bak}")

    con = sqlite3.connect(DB_PATH, timeout=15)
    con.execute("PRAGMA journal_mode=WAL")

    cols = {r[1] for r in con.execute("PRAGMA table_info(parking_slots)")}
    if "reserved_for" not in cols:
        con.execute("ALTER TABLE parking_slots ADD COLUMN reserved_for TEXT")
    if "state" not in cols:
        con.execute("ALTER TABLE parking_slots ADD COLUMN state TEXT DEFAULT 'free'")
        con.execute("UPDATE parking_slots SET state = CASE WHEN is_occupied=1 THEN 'occupied' ELSE 'free' END")
    if "reserved_at" not in cols:
        con.execute("ALTER TABLE parking_slots ADD COLUMN reserved_at TEXT")
    if "confidence" not in cols:
        con.execute("ALTER TABLE parking_slots ADD COLUMN confidence TEXT")

    # 3 zones x 3 slots
    for slot in range(1, 10):
        zone = "ABC"[(slot - 1) // 3]
        if con.execute("SELECT 1 FROM parking_slots WHERE slot_id=?", (slot,)).fetchone():
            con.execute("UPDATE parking_slots SET zone=? WHERE slot_id=?", (zone, slot))
        else:
            con.execute(
                "INSERT INTO parking_slots (slot_id, zone, faculty, is_occupied, plate, reserved_for, state) "
                "VALUES (?,?,NULL,0,NULL,NULL,'free')",
                (slot, zone),
            )

    # dean slots (only fills them in if they are empty)
    con.execute("UPDATE parking_slots SET reserved_for='Dean - FOC' WHERE slot_id=1 AND reserved_for IS NULL")
    con.execute("UPDATE parking_slots SET reserved_for='Dean - FOE' WHERE slot_id=7 AND reserved_for IS NULL")

    # Clear lingering faculty on unoccupied slots
    con.execute("UPDATE parking_slots SET faculty = NULL WHERE is_occupied = 0")

    con.executescript("""
        CREATE TABLE IF NOT EXISTS display_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            type TEXT NOT NULL,
            slot INTEGER,
            name TEXT,
            plate TEXT,
            from_slot INTEGER,
            to_slot INTEGER,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS slot_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            slot_id INTEGER,
            plate TEXT,
            message TEXT,
            created_at TEXT NOT NULL,
            acknowledged INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS departing (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            plate TEXT NOT NULL,
            slot_id INTEGER,
            departed_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sensor_links (
            zone TEXT PRIMARY KEY,
            online INTEGER NOT NULL,
            updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS system_status (
            id INTEGER PRIMARY KEY,
            last_heartbeat TEXT,
            anpr_state TEXT
        );
        CREATE TABLE IF NOT EXISTS gate_commands (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            command TEXT NOT NULL,
            created_at TEXT NOT NULL,
            sent INTEGER NOT NULL DEFAULT 0
        );
    """)

    con.execute("""
        INSERT OR IGNORE INTO system_status (id, last_heartbeat, anpr_state)
        VALUES (1, NULL, 'offline')
    """)

    for z in ("A", "B", "C", "_bridge"):
        con.execute("INSERT OR IGNORE INTO sensor_links (zone, online) VALUES (?, 0)", (z,))

    con.commit()

    print("\nparking_slots now:")
    cur = con.execute(
        "SELECT slot_id, zone, state, is_occupied, plate, reserved_for FROM parking_slots ORDER BY slot_id"
    )
    print([d[0] for d in cur.description])
    for r in cur:
        print(r)
    con.close()
    print("\nDone.")


if __name__ == "__main__":
    main()
