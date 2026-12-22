import cv2
import numpy as np 
import sqlite3
import os
import sys
import select
import time
import re
import logging
from contextlib import closing
from difflib import get_close_matches
from datetime import datetime

import easyocr
from ultralytics import YOLO

try:
    from picamera2 import Picamera2
except ImportError:
    Picamera2 = None

import slot_manager   # slot state machine (lives next to this file)

logging.getLogger("urllib3").setLevel(logging.ERROR)

READER   = None
DETECTOR = None

# ─── CONFIG ───────────────────────────────────────────────────────────────────
MOTION_THRESH           = 5000
COOLDOWN_SEC            = 10
STABILIZATION_DELAY_SEC = 3       # Wait 3 seconds for vehicle to stabilize
DB_PATH                 = os.path.expanduser("~/smartparking/database/parking.db")
CAPTURE_PATH            = os.path.expanduser("~/smartparking/dashboard/static/capture.jpg")
PLATE_CROP_PATH         = os.path.expanduser("~/smartparking/dashboard/static/plate_crop.jpg")


MAIN_SIZE  = (1280, 960)   # full-res, 4:3, used only for the stabilized OCR frame
LORES_SIZE = (320, 240)    # small/cheap stream, 4:3, used for motion detection

# Gates: both servos are on the Zone C ESP32. This program does not drive any servo;
# it asks sensor_bridge.py (via the database) to send OPEN_ENTRY to that board.

# YOLO Plate Detector
MODEL_PATH  = os.path.expanduser('~/smartparking/models/best_ncnn_model')
PLATE_CONF  = 0.4
PLATE_PAD   = 20

MAX_IN_TRANSIT = None
HOLD_MAX_SEC   = 60        # longest the gate holds a car in strict mode
# ──────────────────────────────────────────────────────────────────────────────


# ─── HARDWARE & CAMERA INIT (SAFE WHEN DISCONNECTED) ──────────────────────────
def init_camera():
    if Picamera2 is None:
        print("  [WARN] Picamera2 not available — running in NO-CAMERA simulation mode.")
        return None
    try:
        picam2 = Picamera2()
        config = picam2.create_preview_configuration(
            main={"format": "BGR888", "size": MAIN_SIZE},
            lores={"format": "YUV420", "size": LORES_SIZE},
        )
        picam2.configure(config)
        picam2.start()
        time.sleep(1)
        return picam2
    except Exception as e:
        print(f"  [WARN] Camera not connected ({e}) — running in NO-CAMERA simulation mode.")
        return None


def get_lores_gray(picam2):
    yuv = picam2.capture_array("lores")
    h = LORES_SIZE[1]
    return np.ascontiguousarray(yuv[:h, :])


def open_entry_gate():
    """Ask the Zone C board to open the entry gate. It closes itself after a fixed time."""
    try:
        slot_manager.request_gate("OPEN_ENTRY")
        print("  [GATE] Entry gate requested (Zone C board opens it and closes it itself).")
    except Exception as e:
        print(f"  [WARN] Could not request the entry gate: {e}")


# ─── DRIVER MESSAGES (shown on the 7-inch display) ────────────────────────────
def show_denied(plate):
    try:
        slot_manager.display_event("denied", plate=plate)
    except Exception as e:
        print(f"  [WARN] Could not send 'denied' to the display: {e}")


def show_full():
    try:
        slot_manager.display_event("full")
    except Exception as e:
        print(f"  [WARN] Could not send 'full' to the display: {e}")


def hold_for_transit():
    if MAX_IN_TRANSIT is None:
        return
    waited = 0
    while slot_manager.in_transit_count() >= MAX_IN_TRANSIT and waited < HOLD_MAX_SEC:
        if waited == 0:
            print("  [HOLD] Another car is still in transit - gate waits.")
        time.sleep(1)
        waited += 1


# ─── DATABASE ─────────────────────────────────────────────────────────────────
def get_db():
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.execute("PRAGMA busy_timeout = 15000")
    return con


def update_heartbeat(state):
    try:
        with closing(get_db()) as con:
            con.execute(
                "UPDATE system_status SET last_heartbeat=?, anpr_state=? WHERE id=1",
                (datetime.now().isoformat(), state)
            )
            con.commit()
    except sqlite3.Error as e:
        print(f"  [WARN] Heartbeat write failed: {e}")


def lookup_plate(plate):
    with closing(get_db()) as con:
        cur = con.cursor()
        cur.execute("SELECT plate, owner_name, role, faculty FROM whitelist WHERE plate=?", (plate,))
        row = cur.fetchone()
        if row:
            return row[0], row[1], row[2], row[3]

        cur.execute("SELECT plate, owner_name, role, faculty FROM whitelist")
        all_plates = cur.fetchall()

    plates = [r[0] for r in all_plates]
    matches = get_close_matches(plate, plates, n=1, cutoff=0.8)
    if matches:
        for r in all_plates:
            if r[0] == matches[0]:
                print(f"  [FUZZY] '{plate}' matched to '{matches[0]}'")
                return r[0], r[1], r[2], r[3]

    return None


def log_entry(plate, owner_name, faculty, slot_id):
    try:
        with closing(get_db()) as con:
            con.execute(
                "INSERT INTO entry_log (plate, owner_name, faculty, action, slot_id, timestamp) VALUES (?,?,?,?,?,?)",
                (plate, owner_name, faculty, "entry", slot_id, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            )
            con.commit()
    except sqlite3.Error as e:
        print(f"  [WARN] Entry log write failed: {e}")


def handle_detected_plate(plate):
    """Runs the whitelist lookup, slot reservation, display event, and gate action."""
    print(f"  [PLATE] Detected: {plate}")
    result = lookup_plate(plate)

    if not result:
        # ── DENIED ──
        print(f"  [DENIED] Plate '{plate}' not in whitelist.")
        update_heartbeat("denied")
        slot_manager.raise_alert("unknown_vehicle", None, plate, f"Access denied: plate '{plate}' not in whitelist")
        show_denied(plate)
    else:
        canonical_plate, owner, role, faculty = result
        plate = canonical_plate  # overwrite with canonical whitelisted plate!
        print(f"  [AUTH] {owner} | {role} | {faculty} (Plate: {plate})")

        hold_for_transit()
        slot_id, zone_used = slot_manager.reserve_slot(plate, owner, role, faculty)

        if slot_id is None:
            # ── FULL ──
            print("  [FULL] No slots available — gate stays closed.")
            update_heartbeat("full")
            show_full()
        else:
            # ── GRANTED ──
            update_heartbeat("granted")
            log_entry(plate, owner, faculty, slot_id)
            overflow_note = (f" (overflow → Zone {zone_used})"
                             if zone_used != slot_manager.preferred_zone(faculty) else "")
            print(f"  [SLOT] Reserved Slot {slot_id}{overflow_note}")
            print(f"  [GATE] Opening entry gate for {owner}...")
            open_entry_gate()


# ─── MOTION & YOLO DETECTION ──────────────────────────────────────────────────
def motion_detected(prev_gray, curr_gray):
    if prev_gray is None or curr_gray is None:
        return False
    diff = cv2.absdiff(prev_gray, curr_gray)
    _, th = cv2.threshold(diff, 25, 255, cv2.THRESH_BINARY)
    return cv2.countNonZero(th) > MOTION_THRESH


def detect_plate_region(image):
    global DETECTOR
    results = DETECTOR(image, imgsz=640, conf=PLATE_CONF, verbose=False)
    if not results or len(results[0].boxes) == 0:
        print('  [YOLO] No plate detected')
        return None
    boxes = results[0].boxes
    best_idx = int(boxes.conf.argmax())
    x1, y1, x2, y2 = map(int, boxes.xyxy[best_idx].tolist())
    h, w = image.shape[:2]
    x1 = max(0, x1 - PLATE_PAD)
    y1 = max(0, y1 - PLATE_PAD)
    x2 = min(w, x2 + PLATE_PAD)
    y2 = min(h, y2 + PLATE_PAD)
    conf = float(boxes.conf[best_idx])
    print(f'  [YOLO] Plate at ({x1},{y1})-({x2},{y2})  conf={conf:.2f}')
    crop = image[y1:y2, x1:x2]
    os.makedirs(os.path.dirname(PLATE_CROP_PATH), exist_ok=True)
    cv2.imwrite(PLATE_CROP_PATH, crop)
    return crop


# ─── OCR ──────────────────────────────────────────────────────────────────────
def preprocess_for_ocr(region):
    gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
    enhanced = clahe.apply(gray)
    return enhanced


def run_ocr(region):
    global READER

    enhanced = preprocess_for_ocr(region)
    results = READER.readtext(enhanced)
    if not results:
        return None

    results = [r for r in results if r[2] >= 0.3]
    if not results:
        print("  [OCR] All results below confidence threshold")
        return None

    results.sort(key=lambda r: (r[0][0][1], r[0][0][0]))
    full_text = ''.join([r[1] for r in results])
    avg_confidence = sum(r[2] for r in results) / len(results)

    print(f"  [OCR] Raw regions: {[r[1] for r in results]}")
    print(f"  [OCR] Combined: '{full_text}'  Avg confidence: {avg_confidence:.2f}")

    return clean_plate(full_text)


def clean_plate(text):
    text = text.upper()
    text = re.sub(r'[^A-Z0-9\-]', '', text)
    text = text.replace('O', '0') if text.count('0') == 0 and text.count('O') > 0 else text
    return text


# ─── MAIN LOOP ────────────────────────────────────────────────────────────────
def main():
    print("=== Smart Parking ANPR Starting ===")
    print(f"DB: {DB_PATH}")
    print(f"Motion threshold: {MOTION_THRESH}  |  Cooldown: {COOLDOWN_SEC}s")
    print("Press Ctrl+C to stop.\n")

    print("Initialising Pi Camera dual stream (main=1280x960, lores=320x240)...")
    picam2 = init_camera()

    update_heartbeat("starting")

    # ── NO-CAMERA SIMULATION MODE ──
    if picam2 is None:
        print("\n[NO-CAMERA MODE] Camera is not connected. ANPR heartbeat is active.")
        print("[NO-CAMERA MODE] Type a plate number and press Enter to simulate a car at the gate!\n")
        try:
            while True:
                update_heartbeat("idle")
                # Non-blocking check for typed plate numbers on stdin
                if sys.stdin in select.select([sys.stdin], [], [], 1.0)[0]:
                    line = sys.stdin.readline()
                    if line:
                        plate = clean_plate(line.strip())
                        if plate:
                            handle_detected_plate(plate)
        except KeyboardInterrupt:
            print("\n\nStopped by user.")
        finally:
            update_heartbeat("offline")
            print("Cleanup done. Bye!")
        return

    # ── NORMAL CAMERA MODE ──
    print("Camera stream ready.")
    global READER, DETECTOR
    print("Loading EasyOCR model (one-time)...")
    READER = easyocr.Reader(['en'], gpu=False)
    print("EasyOCR ready!")

    print("Loading YOLO plate detector...")
    DETECTOR = YOLO(MODEL_PATH, task='detect')
    print("YOLO ready!\n")

    last_trigger = 0.0
    last_hb_time = 0.0
    last_capture_time = 0.0
    last_detection_capture = 0.0
    prev_frame = get_lores_gray(picam2)

    try:
        while True:
            now = time.time()
            if now - last_hb_time >= 2.0:
                update_heartbeat("idle")
                last_hb_time = now

            curr_frame = get_lores_gray(picam2)
            if now - last_capture_time >= 1.0 and (now - last_detection_capture >= 15.0):
                os.makedirs(os.path.dirname(CAPTURE_PATH), exist_ok=True)
                cv2.imwrite(CAPTURE_PATH, curr_frame)
                last_capture_time = now

            if (now - last_trigger) < COOLDOWN_SEC:
                prev_frame = curr_frame
                time.sleep(0.05)
                continue

            if motion_detected(prev_frame, curr_frame):
                print(f"\n[{datetime.now().strftime('%H:%M:%S')}] Motion detected!")

                print(f"  Waiting {STABILIZATION_DELAY_SEC} seconds for car to stabilize...")
                update_heartbeat("stabilizing")
                time.sleep(STABILIZATION_DELAY_SEC)

                stabilized_frame = picam2.capture_array("main")
                bgr_frame = cv2.cvtColor(stabilized_frame, cv2.COLOR_RGB2BGR)
                os.makedirs(os.path.dirname(CAPTURE_PATH), exist_ok=True)
                cv2.imwrite(CAPTURE_PATH, bgr_frame)
                last_detection_capture = time.time()

                region = detect_plate_region(bgr_frame)
                if region is None:
                    print('  [YOLO] No plate in frame after stabilization — skipping')
                    last_trigger = time.time()
                    prev_frame = get_lores_gray(picam2)
                    continue

                plate = run_ocr(region)
                if not plate:
                    print("  [WARN] OCR returned nothing usable.")
                    last_trigger = time.time()
                    prev_frame = get_lores_gray(picam2)
                    continue

                handle_detected_plate(plate)
                last_trigger = time.time()

                prev_frame = get_lores_gray(picam2)
                time.sleep(0.05)
                continue

            prev_frame = curr_frame
            time.sleep(0.05)

    except KeyboardInterrupt:
        print("\n\nStopped by user.")
    finally:
        update_heartbeat("offline")
        if picam2 is not None:
            picam2.stop()
        print("Cleanup done. Bye!")


if __name__ == "__main__":
    main()
