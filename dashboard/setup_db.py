"""
Setup and migration script for KDU SmartPark database.
Run this on the Pi before starting app.py or when updating the database schema:

    python3 setup_db.py

What it does:
1. Enables WAL (Write-Ahead Logging) mode on parking.db so anpr.py, sensor_bridge.py,
   and app.py can read/write concurrently without "database is locked" errors.
2. Ensures all tables required by the latest architecture exist:
   - parking_slots (9 slots: A=1-3, B=4-6, C=7-9, with state machine columns)
   - system_status (for ANPR online/offline heartbeat)
   - whitelist (registered staff plates)
   - entry_log (access history)
   - display_events (for live display and 7-inch display)
   - slot_alerts (for misparked, no-show, and unknown car alerts)
   - departing (for cars leaving slots towards the exit gate)
   - sensor_links (for ESP32-S3 zone node heartbeats)
   - gate_commands (for entry/exit servo triggers)
3. If an older 8-slot database exists, migrates it safely to the 9-slot layout.
"""

import os
import sqlite3
from datetime import datetime

DEFAULT_DB_PATH = os.path.expanduser("~/smartparking/database/parking.db")
DB_PATH = os.environ.get("DB_PATH", DEFAULT_DB_PATH)

db_dir = os.path.dirname(os.path.abspath(DB_PATH))
if db_dir:
    os.makedirs(db_dir, exist_ok=True)

conn = sqlite3.connect(DB_PATH)
cursor = conn.cursor()

# 1. Enable WAL mode
cursor.execute("PRAGMA journal_mode=WAL;")
mode = cursor.fetchone()[0]
print(f"Journal mode set to: {mode}")

# 2. Create tables
cursor.executescript("""
    CREATE TABLE IF NOT EXISTS system_status (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        last_heartbeat TEXT,
        anpr_state TEXT
    );

    CREATE TABLE IF NOT EXISTS whitelist (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plate TEXT UNIQUE,
        owner_name TEXT,
        role TEXT,
        faculty TEXT,
        registered_at TEXT
    );

    CREATE TABLE IF NOT EXISTS entry_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plate TEXT NOT NULL,
        owner_name TEXT,
        faculty TEXT,
        action TEXT CHECK(action IN ('entry', 'exit')),
        slot_id INTEGER,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS parking_slots (
        slot_id INTEGER PRIMARY KEY,
        zone TEXT,
        faculty TEXT,
        is_occupied INTEGER DEFAULT 0,
        plate TEXT,
        reserved_for TEXT,
        state TEXT DEFAULT 'free',
        reserved_at TEXT,
        confidence TEXT
    );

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

    CREATE TABLE IF NOT EXISTS gate_commands (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        command TEXT NOT NULL,
        created_at TEXT NOT NULL,
        sent INTEGER NOT NULL DEFAULT 0
    );
""")

# 3. Ensure system_status row 1 exists
cursor.execute("""
    INSERT OR IGNORE INTO system_status (id, last_heartbeat, anpr_state)
    VALUES (1, NULL, 'offline')
""")

# 4. Migrate / upgrade parking_slots schema if needed
cols = {r[1] for r in cursor.execute("PRAGMA table_info(parking_slots)")}
if "reserved_for" not in cols:
    cursor.execute("ALTER TABLE parking_slots ADD COLUMN reserved_for TEXT")
if "state" not in cols:
    cursor.execute("ALTER TABLE parking_slots ADD COLUMN state TEXT DEFAULT 'free'")
    cursor.execute("UPDATE parking_slots SET state = CASE WHEN is_occupied=1 THEN 'occupied' ELSE 'free' END")
if "reserved_at" not in cols:
    cursor.execute("ALTER TABLE parking_slots ADD COLUMN reserved_at TEXT")
if "confidence" not in cols:
    cursor.execute("ALTER TABLE parking_slots ADD COLUMN confidence TEXT")

# 5. Populate / update 9 slots across 3 zones (A=1-3, B=4-6, C=7-9)
for slot in range(1, 10):
    zone = "ABC"[(slot - 1) // 3]
    if cursor.execute("SELECT 1 FROM parking_slots WHERE slot_id=?", (slot,)).fetchone():
        cursor.execute("UPDATE parking_slots SET zone=? WHERE slot_id=?", (zone, slot))
    else:
        cursor.execute(
            "INSERT INTO parking_slots (slot_id, zone, faculty, is_occupied, plate, reserved_for, state) "
            "VALUES (?, ?, NULL, 0, NULL, NULL, 'free')",
            (slot, zone)
        )

# Dean reservations
cursor.execute("UPDATE parking_slots SET reserved_for='Dean - FOC' WHERE slot_id=1 AND reserved_for IS NULL")
cursor.execute("UPDATE parking_slots SET reserved_for='Dean - FOE' WHERE slot_id=7 AND reserved_for IS NULL")

# Clear lingering faculty on empty slots
cursor.execute("UPDATE parking_slots SET faculty = NULL WHERE is_occupied = 0")

conn.commit()
conn.close()

print(f"Setup and verification complete for: {DB_PATH}")
print("All tables ready, 9 slots verified across Zones A, B, and C.")
