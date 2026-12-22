"""Fake backend for developing display.html on a laptop (no sensors needed).
Run:  pip install flask && python mock_display.py   then open http://localhost:5001/display
Put display.html next to this file. Add ?demo=5 to play one entry to slot 5 with no server."""
import threading, time
from flask import Flask, jsonify, request, send_from_directory

app = Flask(__name__, static_folder=".", static_url_path="")
S = {str(i): "free" for i in range(1, 10)}
EV, ONLINE = [], [True]

def ev(**k):
    EV.append(dict(id=len(EV) + 1, **k))

def scenario():
    time.sleep(3)
    while True:
        for n in S:
            S[n] = "held" if n in ("1", "7") else "free"
        S["3"] = "reserved"; ev(type="entry", slot=3, name="Dr. Perera", plate="CAB 1234"); time.sleep(6); S["3"] = "occupied"
        S["8"] = "reserved"; ev(type="entry", slot=8, name="Mr. Fernando", plate="KY 5678"); time.sleep(12); S["8"] = "occupied"
        S["5"] = "reserved"; ev(type="entry", slot=5, name="Dr. Silva", plate="WP 9012"); time.sleep(7)
        S["5"] = "free"; S["6"] = "occupied"; ev(type="correct", slot=6, **{"from": 5, "to": 6}); time.sleep(5)  # parked in the wrong slot
        S["1"] = "reserved"; ev(type="entry", slot=1, name="Dean of FOC", plate="DEAN 001"); time.sleep(6); S["1"] = "occupied"; time.sleep(2)
        S["3"] = "free"; ev(type="exit", slot=3); time.sleep(9)
        ONLINE[0] = False; time.sleep(6); ONLINE[0] = True; time.sleep(5)

@app.route("/api/display")
def api():
    since = request.args.get("since", type=int)
    evs = [] if since is None else [e for e in EV if e["id"] > since]
    return jsonify(slots=S, events=evs, last_id=len(EV), sensors_online=ONLINE[0])

@app.route("/")
@app.route("/display")
def page():
    return send_from_directory(".", "display.html")

if __name__ == "__main__":
    for n in S:
        S[n] = "held" if n in ("1", "7") else "free"
    threading.Thread(target=scenario, daemon=True).start()
    app.run(host="0.0.0.0", port=5001)
