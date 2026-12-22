# Autonomous Parking System

This KDU prototype manages entry, parking space allocation and exit for nine spaces across three zones. A driver follows the display to the assigned space and parks the vehicle.

## How a vehicle moves through the system

1. The Raspberry Pi reads the plate with a Pi camera, a YOLO detector and EasyOCR. The entry process checks the whitelist in SQLite.
2. The slot manager reserves a space and queues an entry gate command. The sensor bridge sends the command over USB serial to the Zone C controller.
3. The display shows the assignment. An IR sensor confirms occupancy when the driver parks.
4. The Zone C controller uses approach and clearance sensors to operate the exit gate. The bridge reports exit events to the slot manager.

## Where to find the code

| Component | Location | Purpose |
| --- | --- | --- |
| Plate recognition | [anpr.py](anpr.py) and [models/](models/) | Camera capture, detection, OCR and admission |
| Slot management | [slot_manager.py](slot_manager.py) | Reservations, occupancy, alerts and gate commands |
| Sensor bridge | [sensors/](sensors/) | USB serial messages and display state |
| Controllers | [esp32/](esp32/) | Zone A handles slots 1–3, B handles 4–6 and C handles 7–9 and both gates |
| Dashboard | [dashboard/](dashboard/) | Flask application, templates, images and database setup |
| Driver display | [display/](display/) | Guidance page and standalone live and mock servers |
| Database | [dashboard/setup_db.py](dashboard/setup_db.py) and [migrate_db.py](migrate_db.py) | Nine-slot setup and migration support |
| Earlier work | [legacy/](legacy/) and [docs/snapshots/](docs/snapshots/) | Previous Pi-controlled gate code and development snapshots |

The root `app.py`, `flask_*.html`, camera occupancy tools and older setup files under `database/` belong to earlier experiments. Use `dashboard/app.py` and `dashboard/setup_db.py` for the nine-slot system. The [earlier revision](https://github.com/Cap1ee/Autonomous-parking-system/tree/2431f3cd9b23dcaecf33991529274e3641c822db) retains the original layout and dashboard reference.

## Try the display without hardware

From the project root, install Flask in a Python environment and start the mock server.

```sh
python3 -m pip install Flask
python3 display/mock_display.py
```

Open [the simulated display](http://localhost:5001/display) to watch sample arrivals, parking changes and departures.

## Run the prototype on a Raspberry Pi

Several components look for the database, model and images under `~/smartparking`. For a fresh checkout, use that directory.

```sh
git clone https://github.com/Cap1ee/Autonomous-parking-system.git ~/smartparking
cd ~/smartparking
```

- Prepare a Python environment with Flask, pySerial, OpenCV, NumPy, EasyOCR, Ultralytics, NCNN and Picamera2. The detector uses `models/best_ncnn_model/`.
- Flash the matching sketch in [zone_a](esp32/zone_a/), [zone_b](esp32/zone_b/) and [zone_c](esp32/zone_c/) to each ESP32-S3. Zone C uses ESP32Servo. Connect the boards to the Pi over USB.
- For a fresh database, run `python3 dashboard/setup_db.py`. Back up any existing database before changing its schema.

Start each process in a separate terminal from `~/smartparking`.

```sh
python3 dashboard/app.py
python3 sensors/sensor_bridge.py
python3 anpr.py
```

Open [the dashboard](http://localhost:5000/) on the Pi. The [whitelist](http://localhost:5000/whitelist) manages registered vehicles and the [driver display](http://localhost:5000/display) shows guidance.

For a manual sensor test, use `python3 sensors/sensor_bridge.py --fake` in place of the hardware bridge with a test database. The bridge accepts snapshots such as `A,0,1,0` for a car in slot 2.
