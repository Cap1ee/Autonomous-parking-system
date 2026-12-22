// KDU Smart Park - Zone C ESP32-S3
// Slots 7-9 + BOTH gates:
//   * Entry gate (servo, GPIO 17): opened by the Pi with "OPEN_ENTRY",
//     closes itself after ENTRY_OPEN_MS.
//   * Exit gate  (servo, GPIO 18): opened by its own approach IR sensor,
//     closed once the car has passed the clearance IR sensor.
//
// Lines sent TO the Pi (all start with the zone letter, so sensor_bridge.py
// can read them):
//   C,s1,s2,s3        slot snapshot, once per second (also the heartbeat)
//   C,READY           board (re)booted
//   C,EXIT_CAR        one car just triggered the exit approach sensor
//   C,ENTRY_OPEN  C,ENTRY_CLOSED  C,EXIT_OPEN  C,EXIT_CLOSED   (info)
//   C,EXIT_TIMEOUT    exit gate closed by the idle failsafe (no car came)
// Lines accepted FROM the Pi:
//   OPEN_ENTRY        open the entry gate (re-arms the timer if already open)

#include <ESP32Servo.h>

const char* ZONE_ID = "C";

// ---- Parking slots ---------------------------------------------------------
const int sensorPins[] = {4, 5, 6};
const int ledPins[]    = {12, 13, 14};
const int SLOT_COUNT   = 3;
bool occupied[SLOT_COUNT] = {false, false, false};

// ---- Gates -----------------------------------------------------------------
const int APPROACH_SENSOR = 7;    // exit gate: car waiting to leave
const int CLEAR_SENSOR    = 8;    // exit gate: car under / just past the gate
const int EXIT_SERVO_PIN  = 18;
const int ENTRY_SERVO_PIN = 17;

// CALIBRATE THESE. Each gate has its own pair, because a servo mounted
// the other way round needs the numbers swapped (e.g. closed = 90, open = 0).
const int EXIT_CLOSED  = 0;
const int EXIT_OPEN    = 90;
const int ENTRY_CLOSED = 0;
const int ENTRY_OPEN   = 90;

const unsigned long ENTRY_OPEN_MS        = 5000;   // entry gate stays open this long
const unsigned long EXIT_IDLE_CLOSE_MS   = 20000;  // exit failsafe: nothing detected for this long
const unsigned long EXIT_CLEAR_HOLD_MS   = 1000;   // both sensors clear this long = car has gone
const unsigned long APPROACH_DEBOUNCE_MS = 200;    // approach must stay blocked this long to count

Servo entryGate;
Servo exitGate;

// entry state
bool entryIsOpen = false;
unsigned long entryCloseAt = 0;

// exit state
bool exitIsOpen = false;
bool vehiclePassed = false;
unsigned long clearSince = 0;
unsigned long lastActivity = 0;
unsigned long approachSince = 0;
bool approachWasConfirmed = false;

void sendEvent(const char* name) {
  Serial.print(ZONE_ID);
  Serial.print(",");
  Serial.println(name);
}

// ---- Slot sensors ----------------------------------------------------------
bool readOccupied(int pin) {
  int lowCount = 0;
  for (int i = 0; i < 5; i++) {
    if (digitalRead(pin) == LOW) lowCount++;
    delay(5);
  }
  return lowCount >= 3;
}

void sendParkingStatus() {
  static unsigned long lastSend = 0;
  if (millis() - lastSend >= 1000) {
    Serial.print(ZONE_ID);
    for (int i = 0; i < SLOT_COUNT; i++) {
      Serial.print(",");
      Serial.print(occupied[i] ? 1 : 0);
    }
    Serial.println();
    lastSend = millis();
  }
}

// ---- Entry gate ------------------------------------------------------------
void openEntry() {
  entryCloseAt = millis() + ENTRY_OPEN_MS;   // a second car re-arms the timer
  if (!entryIsOpen) {
    entryGate.write(ENTRY_OPEN);
    entryIsOpen = true;
    sendEvent("ENTRY_OPEN");
  }
}

void updateEntry() {
  if (entryIsOpen && (long)(millis() - entryCloseAt) >= 0) {
    entryGate.write(ENTRY_CLOSED);
    entryIsOpen = false;
    sendEvent("ENTRY_CLOSED");
  }
}

// ---- Exit gate -------------------------------------------------------------
void openExit() {
  lastActivity = millis();
  if (!exitIsOpen) {
    exitGate.write(EXIT_OPEN);
    exitIsOpen = true;
    vehiclePassed = false;
    clearSince = 0;
    sendEvent("EXIT_OPEN");
  }
}

void closeExit() {
  exitGate.write(EXIT_CLOSED);
  exitIsOpen = false;
  vehiclePassed = false;
  clearSince = 0;
  sendEvent("EXIT_CLOSED");
}

void updateExit() {
  unsigned long now = millis();

  // Assumes active-LOW sensors (LOW = car in front of the sensor)
  bool approachBlocked = digitalRead(APPROACH_SENSOR) == LOW;
  bool clearBlocked    = digitalRead(CLEAR_SENSOR) == LOW;

  // Debounce the approach sensor, then react to the moment it becomes blocked.
  if (approachBlocked) {
    if (approachSince == 0) approachSince = now;
  } else {
    approachSince = 0;
  }
  bool approachConfirmed = approachSince != 0 && (now - approachSince >= APPROACH_DEBOUNCE_MS);

  if (approachConfirmed && !approachWasConfirmed) {
    openExit();
  }
  approachWasConfirmed = approachConfirmed;

  if (!exitIsOpen) return;

  bool bothClear = !approachBlocked && !clearBlocked;
  if (!bothClear) lastActivity = now;
  if (clearBlocked && !vehiclePassed) {
    vehiclePassed = true;
    sendEvent("EXIT_CAR");   // tells the Pi the car has cleared through the exit gate
  }

  // Normal close: a car reached the clearance sensor, then both sensors stayed clear.
  if (vehiclePassed && bothClear) {
    if (clearSince == 0) clearSince = now;
    if (now - clearSince >= EXIT_CLEAR_HOLD_MS) {
      closeExit();
      return;
    }
  } else {
    clearSince = 0;
  }

  // Failsafe: opened but nobody came. Only counts while both sensors are clear,
  // so the gate can never close on a car that is sitting at a sensor.
  if (bothClear && now - lastActivity >= EXIT_IDLE_CLOSE_MS) {
    closeExit();
    sendEvent("EXIT_TIMEOUT");
  }
}

// ---- Commands from the Pi --------------------------------------------------
void readPiCommands() {
  static String command = "";
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') {
      command.trim();
      if (command == "OPEN_ENTRY") openEntry();
      command = "";
    } else if (c != '\r' && command.length() < 40) {
      command += c;
    }
  }
}

void setup() {
  Serial.begin(115200);

  for (int i = 0; i < SLOT_COUNT; i++) {
    pinMode(sensorPins[i], INPUT_PULLUP);
    pinMode(ledPins[i], OUTPUT);
  }
  pinMode(APPROACH_SENSOR, INPUT_PULLUP);
  pinMode(CLEAR_SENSOR, INPUT_PULLUP);

  // Two servos: reserve separate PWM timers so they never interfere.
  ESP32PWM::allocateTimer(0);
  ESP32PWM::allocateTimer(1);

  entryGate.setPeriodHertz(50);
  entryGate.attach(ENTRY_SERVO_PIN, 500, 2400);
  entryGate.write(ENTRY_CLOSED);

  exitGate.setPeriodHertz(50);
  exitGate.attach(EXIT_SERVO_PIN, 500, 2400);
  exitGate.write(EXIT_CLOSED);

  sendEvent("READY");
}

void loop() {
  readPiCommands();

  for (int i = 0; i < SLOT_COUNT; i++) {
    occupied[i] = readOccupied(sensorPins[i]);
    digitalWrite(ledPins[i], occupied[i] ? HIGH : LOW);
  }

  updateEntry();
  updateExit();
  sendParkingStatus();

  delay(10);
}
