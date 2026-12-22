# Autonomous Vehicle Parking System

**KDU Smart Park** is a nine-space parking prototype for authorised staff at General Sir John Kotelawala Defence University (KDU). It checks a vehicle’s number plate at the entrance, assigns a space, shows the driver how to reach it and records the departure. The driver steers and parks the vehicle.

A Raspberry Pi 4 runs plate recognition, allocation and the staff dashboard locally. Three ESP32-S3 boards report occupancy over wired USB serial links. The system can manage parking without Wi-Fi or a cloud recognition service.

[Try the display](#try-the-display-without-hardware) · [System design](#system-design) · [Test results](#test-results) · [Raspberry Pi setup](#raspberry-pi-setup) · [Repository guide](#repository-guide)

## Try the display without hardware

From the repository root, run the mock server in a Python environment with Flask.

```sh
python3 -m pip install Flask
python3 display/mock_display.py
```

Open [the simulated car park](http://localhost:5001/display) to watch arrivals, a driver parking in a different space, departures and a sensor outage. For a single animated route, open [the slot 5 demo](http://localhost:5001/display?demo=5). This demo uses sample data and needs no camera, database or controllers.

## System design

```mermaid
flowchart TD
    Camera["Entry camera"] --> ANPR["YOLO11n and EasyOCR"]
    ANPR -->|Matched plate| Slots["Slot manager"]
    Slots <--> DB[("SQLite")]
    DB <--> Web["Flask dashboard"]
    Web --> Screen["7-inch driver display"]
    DB -->|Gate commands| Bridge["USB serial bridge"]
    Bridge -->|Occupancy and exit events| Slots
    AB["Zones A and B"] -->|Slot readings| Bridge
    C["Zone C"] -->|Slot readings and exits| Bridge
    Bridge -->|OPEN_ENTRY| C
    C --> Gates["Entry and exit servos"]
```

Zone C handles both gates on the same board that monitors spaces 7–9. The Pi decides who may enter. The board controls gate timing and operates the exit locally, without a second camera.

### From entry to exit

1. **Identify the vehicle.** Motion triggers a three-second wait for the vehicle to settle. YOLO11n locates the plate in a 1280 × 960 frame and EasyOCR reads the crop. The Pi checks the whitelist for an exact match, then tries a similarity match with a cutoff of 0.8.
2. **Reserve a space.** The slot manager checks the driver’s preferred zone and then the overflow zones. If the plate has no match or no eligible space is free, the entry gate stays closed.
3. **Guide the driver.** The bridge sends `OPEN_ENTRY` to Zone C. The gate opens for five seconds and a 7-inch display animates the route to the assigned space. The display also shows available spaces and warns when sensors go offline.
4. **Confirm parking.** Each board reports three infrared (IR) sensor readings every second. A reading must stay stable for four seconds before the Pi accepts the change. An unconfirmed reservation expires after 180 seconds and raises a no-show alert.
5. **Record the exit.** When a space clears, the Pi frees it and queues its plate. Two IR sensors control the exit sequence. The Pi matches the exit event to the oldest queued plate. If the queue stays empty for ten seconds, it logs `UNKNOWN` and raises an alert.

### Allocation rules

The car park has three zones. Zone A contains spaces 1–3, Zone B contains 4–6 and Zone C contains 7–9. **Seven spaces are available for general allocation.**

| Driver | Allocation order |
| --- | --- |
| Medicine, Computing and non-academic staff | A → B → C |
| Engineering staff | C → B → A |
| Dean of Computing | Space 1, then a general space if needed |
| Dean of Engineering | Space 7, then a general space if needed |

Spaces 1 and 7 stay off the general list even when empty. If a dean’s space is occupied on arrival, the dashboard raises an alert.

### What happens when a driver parks elsewhere?

A reservation predicts where a vehicle will park. An IR sensor confirms whether a space is occupied, but cannot identify the vehicle.

Suppose a Medicine staff member has the only pending reservation, for **space 2 in Zone A**, but parks in **space 5 in Zone B**, which is free. The system releases space 2, marks space 5 occupied and flags both the space and zone mismatch. The dashboard marks the inferred plate with an amber asterisk.

When several reservations are pending, the system uses the oldest one. With no pending reservation, it records an unknown vehicle. If a zone stops reporting for six seconds, the dashboard flags the link as offline and retains the last known occupancy.

## Test results

The figures below come from the project’s final report (Chapters 5–6).

| Test | Reported result |
| --- | --- |
| YOLO11n plate detection on the validation set | mAP@0.50 of 0.959 and mAP@0.50–0.95 of 0.659 |
| Detector precision and recall | 0.887 precision and 0.902 recall |
| End-to-end plate reading at the model gate | 18 of 20 trials |
| IR occupancy detection with model cars | 17 of 20 trials |
| Slot manager logic | 13 of 13 checks passed |
| Serial parser | 10 of 10 valid and malformed inputs handled correctly |

On a Linux test machine, reservations averaged **0.64 ms** and sensor updates **0.41 ms** across 200 calls each. These measurements exclude camera processing, gate movement and sensor delays. The benchmark ran separately from the Raspberry Pi trials.

### Prototype limitations

- **Vehicle identity.** Two cars can swap reserved spaces or exit in a different order from when they left their spaces. Occupancy counts can remain correct while the log associates a plate with the wrong vehicle.
- **Detection conditions.** The detector was trained on 241 images. The small model-car trials do not establish accuracy across weather and lighting conditions. Direct sunlight and dark or matte surfaces can affect the IR sensors.
- **Dashboard access.** The Flask app has no built-in login. Keep the prototype on a trusted network with test records. Add authentication, role-based permissions and a plate-log retention policy before wider deployment.

## Raspberry Pi setup

Several modules use paths under `~/smartparking`. Clone the repository there on the Pi.

```sh
git clone https://github.com/Cap1ee/Autonomous-parking-system.git ~/smartparking
cd ~/smartparking
```

### Hardware and firmware

The prototype uses a Raspberry Pi 4 with Camera Module v2, a 7-inch 1024 × 600 HDMI display, three ESP32-S3 boards, eleven IR sensors and two servos. Flash the matching sketch to each board using the Arduino IDE and ESP32 board support. Zone C also requires ESP32Servo.

| Board | Sketch | GPIO assignments |
| --- | --- | --- |
| A | [zone_a.ino](esp32/zone_a/zone_a.ino) | Slot sensors 4, 5, 6 and LEDs 12, 13, 14 |
| B | [zone_b.ino](esp32/zone_b/zone_b.ino) | Slot sensors 4, 5, 6 and LEDs 12, 13, 14 |
| C | [zone_c.ino](esp32/zone_c/zone_c.ino) | Same slot pins, exit approach and clearance sensors 7 and 8, entry and exit servos 17 and 18 |

Connect the three boards to the Pi over USB. The bridge reads zone identifiers from serial messages at 115200 baud.

### Software and startup

1. Prepare a Python environment with Flask, pySerial, OpenCV, NumPy, EasyOCR, Ultralytics, NCNN and Picamera2. The repository includes the [NCNN detector](models/best_ncnn_model/).
2. For a fresh database, run `python3 dashboard/setup_db.py`. This creates `database/parking.db` and the nine spaces. Back up any existing database before changing its schema.
3. Run each command below in a separate terminal from `~/smartparking`.

```sh
python3 dashboard/app.py
python3 sensors/sensor_bridge.py
python3 anpr.py
```

On the Pi, open the [staff dashboard](http://localhost:5000/) to inspect occupancy, alerts and entry logs. Register test vehicles in the [whitelist](http://localhost:5000/whitelist) and open the [driver display](http://localhost:5000/display) on the HDMI screen.

For a manual test with a disposable database, run `python3 sensors/sensor_bridge.py --fake` in place of the hardware bridge. Enter `A,0,1,0` to simulate an occupied space 2 in Zone A.

## Repository guide

| Path | Purpose |
| --- | --- |
| [anpr.py](anpr.py) and [models/](models/) | Entry camera, plate detection, OCR and whitelist matching |
| [slot_manager.py](slot_manager.py) | Reservations, occupancy, alerts, departure queue and gate commands |
| [sensors/](sensors/) and [esp32/](esp32/) | Serial bridge, sensor processing and controller firmware |
| [dashboard/](dashboard/) | Flask app, database setup, templates and static assets |
| [display/](display/) | Driver guidance page and standalone mock and live servers |
| [migrate_db.py](migrate_db.py) | Migration support for the earlier slot layout |
| [legacy/](legacy/) and [docs/snapshots/](docs/snapshots/) | Previous gate implementation and development snapshots |

For the nine-space build, use [dashboard/app.py](dashboard/app.py) and [dashboard/setup_db.py](dashboard/setup_db.py). The root `app.py`, `flask_*.html`, camera-based occupancy scripts and setup files in `database/` belong to earlier experiments.
