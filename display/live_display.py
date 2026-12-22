"""Live backend for display.html: same API as mock_display.py, but the slot
colours come from the real sensors via state.json (written by display_state.py).
Put this file next to display.html and run:  python3 live_display.py
Then open http://localhost:5001/display
"""
import json
import os

from flask import Flask, jsonify, request, send_from_directory

STATE_FILE = os.path.expanduser("~/smartparking/display/state.json")

app = Flask(__name__, static_folder=".", static_url_path="")


def load():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {
            "slots": {str(i): "held" if i in (1, 7) else "free" for i in range(1, 10)},
            "events": [],
            "links": {},
            "last_id": 0,
        }


@app.route("/api/display")
def api():
    state = load()
    since = request.args.get("since", type=int)
    events = [] if since is None else [e for e in state["events"] if e["id"] > since]
    links = state.get("links", {})
    online = all(links.values()) if links else True
    return jsonify(slots=state["slots"], events=events,
                   last_id=state["last_id"], sensors_online=online)


@app.route("/")
@app.route("/display")
def page():
    return send_from_directory(".", "display.html")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001)
