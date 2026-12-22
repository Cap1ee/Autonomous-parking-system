"""sensor_bridge.py — USB-serial link between the ESP32-S3 sensor nodes and the Pi.

Chain:  IR sensor -> ESP32-S3 -> USB cable -> THIS FILE -> slot_manager -> database
Gates:  anpr.py -> slot_manager.request_gate() -> THIS FILE -> OPEN_ENTRY -> Zone C board
        Zone C board opens the exit gate itself and sends C,EXIT_CAR for each leaving car.

Real hardware (three ESP32-S3 boards plugged into the Pi's USB ports):
    pip install pyserial
    python3 sensor_bridge.py

Fake-sensor test mode (no hardware — develop on a laptop):
    python3 sensor_bridge.py --fake                      # type lines yourself
    python3 sensor_bridge.py --fake sensor_scenario.txt  # play a scripted scenario
"""

import glob
import os
import sys
import threading
import time

# Allow importing slot_manager from the parent ~/smartparking directory
sys.path.insert(0, os.path.expanduser("~/smartparking"))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import slot_manager

try:
    import display_state          # optional legacy fallback for state.json
except ImportError:
    display_state = None

BAUD = 115200
HB_TIMEOUT = 6.0          # seconds without a heartbeat before a zone goes "offline"
SENSOR_STABLE_SEC = 4.0   # a slot reading must hold this long before it is accepted
ZONES = ("A", "B", "C")

_lock = threading.Lock()
_ds_lock = threading.Lock()   # one writer at a time into display_state
_last_hb = {}             # zone -> time.monotonic() of last heartbeat
_last_db_sync = {}        # zone -> time.monotonic() of last DB link refresh
_online = {}              # zone -> bool
_last_val = {}            # (zone, kind, num) -> last value seen, to drop repeats
_pending = {}             # slot num -> (value, time it changed), waiting to be stable
_accepted = {}            # slot num -> value accepted after the stable hold

EXIT_GRACE_SEC = 10.0         # wait this long for the slot sensor to name the leaving car
GATE_COMMAND_MAX_AGE = 15.0   # a gate command older than this is dropped (car long gone)
GATE_INFO = {"ENTRY_OPEN", "ENTRY_CLOSED", "EXIT_OPEN", "EXIT_CLOSED", "EXIT_TIMEOUT"}

_ports = {}               # zone -> open serial port of that board (learned from its lines)
_port_lock = threading.Lock()
_write_lock = threading.Lock()
_pending_exits = []       # monotonic times of exit-gate cars not yet matched to a plate
_fake = False


def _zone_of(num):
    return ZONES[(num - 1) // 3]


def _show_slot(num, occupied):
    try:
        slot_manager.sensor_changed(num, occupied)
    except Exception as e:
        print(f"[slot_manager] could not update slot {num}: {e}", flush=True)

    if display_state is not None:
        try:
            with _ds_lock:
                display_state.set_slot(num, occupied)
        except Exception as e:
            print(f"[display] could not update slot {num}: {e}", flush=True)


def _show_link(zone, online):
    try:
        slot_manager.set_link(zone, online)
    except Exception as e:
        print(f"[slot_manager] could not update zone {zone} link: {e}", flush=True)

    if display_state is not None:
        try:
            with _ds_lock:
                display_state.set_link(zone, online)
        except Exception as e:
            print(f"[display] could not update zone {zone} link: {e}", flush=True)


# --------------------------------------------------------------------------
# Raw events come in here; slot changes wait for the stable time.
# --------------------------------------------------------------------------

def handle_event(zone, kind, num, value):
    """Called for every parsed sensor event.

    zone: 'A' | 'B' | 'C'
    kind: 'SLOT' | 'EXIT' | 'READY'
    num:  slot number (1-9) for SLOT, None otherwise
    value: 1/0 for SLOT and EXIT, None for READY
    """
    if kind == "SLOT":
        with _lock:
            _pending[num] = (value, time.monotonic())   # accepted later by settle_slots()
    elif kind == "EXIT":                 # old-style level signal: 1 = car at the exit
        if value:
            _exit_car()
        else:
            print("[sensor] exit-gate sensor cleared", flush=True)
    elif kind == "EXIT_CAR":             # new: one line per car that triggers the exit gate
        _exit_car()
    elif kind == "EXIT_TIMEOUT":
        print("[gate] exit gate closed by its idle failsafe (nobody came)", flush=True)
        try:
            slot_manager.raise_alert("exit_gate_timeout", None, None,
                                     "Exit gate opened but no car passed; closed by failsafe")
        except Exception as e:
            print(f"[slot_manager] could not raise alert: {e}", flush=True)
    elif kind in GATE_INFO:
        print(f"[gate] zone {zone}: {kind}", flush=True)
    elif kind == "READY":
        print(f"[sensor] zone {zone} board (re)booted", flush=True)


def settle_slots():
    """Accept a slot change once it has held for SENSOR_STABLE_SEC.

    Runs once a second from the watchdog."""
    now = time.monotonic()
    ready = []
    with _lock:
        for num, (value, t) in list(_pending.items()):
            if now - t >= SENSOR_STABLE_SEC:
                del _pending[num]
                if _accepted.get(num) != value:      # flipped back before settling = no change
                    _accepted[num] = value
                    ready.append((num, value))
    for num, value in sorted(ready):
        state = "OCCUPIED" if value else "FREE"
        print(f"[sensor] zone {_zone_of(num)} slot {num} -> {state}", flush=True)
        _show_slot(num, bool(value))


def sensors_online():
    """True only if all three zones have sent a heartbeat recently."""
    with _lock:
        return all(_online.get(z, False) for z in ZONES)


# --------------------------------------------------------------------------
# Line parsing
# --------------------------------------------------------------------------

def _beat(zone):
    came_online = False
    sync_now = False
    now = time.monotonic()
    with _lock:
        _last_hb[zone] = now
        if not _online.get(zone, False):
            _online[zone] = True
            came_online = True
            _last_db_sync[zone] = now
        elif now - _last_db_sync.get(zone, 0.0) >= 5.0:
            sync_now = True
            _last_db_sync[zone] = now
    if came_online:
        print(f"[link] zone {zone} ONLINE", flush=True)
        _show_link(zone, True)
    elif sync_now:
        _show_link(zone, True)


SLOT_BASE = {"A": 1, "B": 4, "C": 7}


def parse_snapshot(line):
    """Snapshot line from the zone boards:  A,1,0,0   or, zone C only,  C,0,1,0,1
    (zone, slot states in order, then the exit-gate sensor on zone C).
    Every snapshot also counts as a heartbeat. Returns a list of events or None."""
    parts = line.strip().split(",")
    if len(parts) not in (4, 5) or parts[0] not in ZONES:
        return None
    if any(p not in ("0", "1") for p in parts[1:]):
        return None
    zone = parts[0]
    if len(parts) == 5 and zone != "C":
        return None
    _beat(zone)
    evs = [(zone, "SLOT", SLOT_BASE[zone] + i, int(parts[1 + i])) for i in range(3)]
    if len(parts) == 5:
        evs.append((zone, "EXIT", None, int(parts[4])))
    return evs


def parse_line(line):
    """Parse one protocol line. Returns (zone, kind, num, value) or None."""
    parts = line.strip().split(",")
    if len(parts) < 2 or parts[0] not in ZONES:
        return None
    zone, kind = parts[0], parts[1]
    if kind == "HB":
        _beat(zone)
        return None                      # heartbeats are not slot_manager events
    if kind == "READY":
        return (zone, kind, None, None)
    if kind == "EXIT_CAR":
        return (zone, kind, None, 1)
    if kind in GATE_INFO:
        return (zone, kind, None, None)
    if kind == "SLOT" and len(parts) == 4:
        try:
            num, value = int(parts[2]), int(parts[3])
        except ValueError:
            return None
        if not (1 <= num <= 9) or value not in (0, 1):
            return None
        return (zone, kind, num, value)
    if kind == "EXIT" and len(parts) == 3:
        try:
            value = int(parts[2])
        except ValueError:
            return None
        if value not in (0, 1):
            return None
        return (zone, kind, None, value)
    return None


def dispatch(ev):
    zone, kind, num, value = ev
    if kind in ("SLOT", "EXIT"):
        key = (zone, kind, num)
        with _lock:
            if _last_val.get(key) == value:
                return                      # repeat of an unchanged value
            _last_val[key] = value
    handle_event(*ev)


def feed_line(line):
    """Parse one raw line (snapshot or SLOT/EXIT/HB/READY format) and dispatch changes."""
    evs = parse_snapshot(line)
    if evs is None:
        ev = parse_line(line)
        evs = [ev] if ev is not None else []
    for ev in evs:
        dispatch(ev)


# --------------------------------------------------------------------------
# Exit gate: match each leaving car to a plate
# --------------------------------------------------------------------------

def _exit_car():
    """One car just triggered the exit sensor (the board already opened the gate).

    The slot sensor needs a few seconds to confirm a car left its slot, so the
    plate may not be on the departing list yet. If it is not, wait up to
    EXIT_GRACE_SEC (see resolve_pending_exits) and only then log UNKNOWN."""
    print("[sensor] car at the exit gate", flush=True)
    try:
        plate = slot_manager.exit_triggered(force=False)
    except Exception as e:
        print(f"[slot_manager] exit_triggered error: {e}", flush=True)
        return
    if plate is not None:
        print(f"[sensor] exit logged for plate={plate}", flush=True)
        return
    with _lock:
        _pending_exits.append(time.monotonic())


def resolve_pending_exits():
    with _lock:
        waiting = list(_pending_exits)
    for t in waiting:                                   # oldest first
        force = (time.monotonic() - t) >= EXIT_GRACE_SEC
        try:
            plate = slot_manager.exit_triggered(force=force)
        except Exception as e:
            print(f"[slot_manager] exit_triggered error: {e}", flush=True)
            return
        if plate is None:
            return                                      # nothing for the oldest yet, so nothing for the rest
        with _lock:
            if t in _pending_exits:
                _pending_exits.remove(t)
        print(f"[sensor] exit logged for plate={plate}", flush=True)


# --------------------------------------------------------------------------
# Gate commands: anpr.py leaves a request in the database, this sends it
# --------------------------------------------------------------------------

def send_to_zone(zone, text):
    """Write one command line to the board of that zone. False if it is not reachable."""
    if _fake:
        print(f"[fake] -> zone {zone}: {text}", flush=True)
        return True
    with _port_lock:
        ser = _ports.get(zone)
    if ser is None:
        return False
    try:
        with _write_lock:
            ser.write((text + "\n").encode())
            ser.flush()
        return True
    except Exception as e:
        print(f"[bridge] write to zone {zone} failed: {e}", flush=True)
        return False


def gate_dispatcher():
    last_err = 0.0
    while True:
        time.sleep(0.2)
        try:
            commands = slot_manager.pending_gate_commands()
            for cmd_id, command, age in commands:
                if age > GATE_COMMAND_MAX_AGE:
                    slot_manager.mark_gate_command(cmd_id, 2)
                    print(f"[gate] {command} dropped after {age:.0f}s - Zone C board not reachable", flush=True)
                elif send_to_zone("C", command):
                    slot_manager.mark_gate_command(cmd_id, 1)
                    print(f"[gate] sent {command} to zone C", flush=True)
                # otherwise keep it and try again on the next pass
        except Exception as e:
            if time.monotonic() - last_err > 10:
                print(f"[gate] dispatcher error: {e}", flush=True)
                last_err = time.monotonic()


def start_background():
    threading.Thread(target=watchdog, daemon=True).start()
    threading.Thread(target=gate_dispatcher, daemon=True).start()


# --------------------------------------------------------------------------
# Heartbeat watchdog (also settles slot changes and runs slot_manager.sweep)
# --------------------------------------------------------------------------

def watchdog():
    """Marks a zone offline if its heartbeats stop, accepts stable slot changes,
    and runs slot_manager housekeeping (reservation timeouts & bridge heartbeat)."""
    while True:
        time.sleep(1)
        now = time.monotonic()
        went_offline = []
        with _lock:
            for z in ZONES:
                if _online.get(z, False) and now - _last_hb.get(z, 0) > HB_TIMEOUT:
                    _online[z] = False
                    went_offline.append(z)
        for z in went_offline:
            print(f"[link] zone {z} OFFLINE (no heartbeat)", flush=True)
            _show_link(z, False)
        settle_slots()
        resolve_pending_exits()
        try:
            slot_manager.sweep()
        except Exception as e:
            print(f"[slot_manager] sweep error: {e}", flush=True)


# --------------------------------------------------------------------------
# Real hardware mode
# --------------------------------------------------------------------------

def run_real():
    try:
        import serial
    except ImportError:
        sys.exit("pyserial not installed — run: pip install pyserial")

    ports = sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*"))
    if not ports:
        print("[bridge] waiting for /dev/ttyUSB* or /dev/ttyACM* devices...", flush=True)
    else:
        print(f"[bridge] found ports: {', '.join(ports)}", flush=True)

    active = set()

    def reader(port):
        ser_ref = [None]
        try:
            with serial.Serial(port, BAUD, timeout=1) as ser:
                ser_ref[0] = ser
                print(f"[bridge] reading {port}", flush=True)
                buf = b""
                while True:
                    data = ser.read(256)
                    if not data:
                        continue
                    buf += data
                    while b"\n" in buf:
                        raw, buf = buf.split(b"\n", 1)
                        line = raw.decode(errors="replace").strip()
                        # a board's lines start with its zone letter: remember which port is which zone
                        if len(line) > 1 and line[1] == "," and line[0] in ZONES:
                            with _port_lock:
                                if _ports.get(line[0]) is not ser:
                                    _ports[line[0]] = ser
                                    print(f"[bridge] zone {line[0]} is on {port}", flush=True)
                        feed_line(line)
        except Exception as e:
            print(f"[bridge] {port} lost: {e}", flush=True)
        finally:
            with _port_lock:
                for z in [z for z, p in _ports.items() if p is ser_ref[0]]:
                    del _ports[z]
            active.discard(port)            # the loop below picks it up again

    start_background()
    print("[bridge] running. Ctrl+C to stop.", flush=True)
    while True:                              # re-scan so a re-plugged or renumbered board is found
        for p in sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*")):
            if p not in active:
                active.add(p)
                threading.Thread(target=reader, args=(p,), daemon=True).start()
        time.sleep(3)


# --------------------------------------------------------------------------
# Fake-sensor test mode
# --------------------------------------------------------------------------

def run_fake(path):
    global _fake
    _fake = True
    print("[fake] fake-sensor mode — no hardware needed.", flush=True)
    start_background()
    if path is None:
        print("[fake] type protocol lines (e.g. A,SLOT,3,1 or C,EXIT,1), "
              "Ctrl+C to quit:", flush=True)
        try:
            for line in sys.stdin:
                feed_line(line)
        except KeyboardInterrupt:
            pass
        return

    print(f"[fake] playing scenario: {path}", flush=True)
    try:
        with open(path) as f:
            lines = f.readlines()
    except OSError as e:
        sys.exit(f"cannot open {path}: {e}")
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("wait"):
            try:
                time.sleep(float(line.split()[1]))
            except (IndexError, ValueError):
                pass
            continue
        print(f"[fake] <- {line}", flush=True)
        feed_line(line)
    time.sleep(max(SENSOR_STABLE_SEC, EXIT_GRACE_SEC) + 1.5)      # let the last changes settle before exiting
    print("[fake] scenario finished.", flush=True)


# --------------------------------------------------------------------------

if __name__ == "__main__":
    if "--fake" in sys.argv:
        i = sys.argv.index("--fake")
        scenario = sys.argv[i + 1] if i + 1 < len(sys.argv) else None
        run_fake(scenario)
    else:
        run_real()
