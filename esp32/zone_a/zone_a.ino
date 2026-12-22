// KDU Smart Park - Zone A ESP32-S3
// Slots 1-3
//
// Lines sent TO the Pi (sensor_bridge.py reads them):
//   A,s1,s2,s3        slot snapshot, once per second (also the heartbeat)
//   A,READY           board (re)booted

const char* ZONE_ID = "A";

// ---- Parking slots ---------------------------------------------------------
const int sensorPins[] = {4, 5, 6};
const int ledPins[]    = {12, 13, 14};
const int SLOT_COUNT   = 3;
bool occupied[SLOT_COUNT] = {false, false, false};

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

void setup() {
  Serial.begin(115200);

  for (int i = 0; i < SLOT_COUNT; i++) {
    pinMode(sensorPins[i], INPUT_PULLUP);
    pinMode(ledPins[i], OUTPUT);
  }

  sendEvent("READY");
}

void loop() {
  for (int i = 0; i < SLOT_COUNT; i++) {
    occupied[i] = readOccupied(sensorPins[i]);
    digitalWrite(ledPins[i], occupied[i] ? HIGH : LOW);
  }

  sendParkingStatus();
  delay(10);
}
