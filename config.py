"""Settings. Everything private (addresses, location, camera position) lives in config.json, which is not committed.
Passwords are never stored in config.json: they come from environment variables (see README)."""
import json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.environ.get("PUMP_CONFIG") or os.path.join(HERE, "config.json")
try:
    with open(PATH) as f: _c = json.load(f)
except FileNotFoundError:
    sys.exit("No config.json found. Copy config.example.json to config.json and fill it in. (looked at %s)" % PATH)

def _need(key):
    if key not in _c: sys.exit("config.json is missing \"%s\". See config.example.json." % key)
    return _c[key]

PLUG_IP = _need("plug_ip")
CAMERA_IP = _need("camera_ip")
OUTLET = _c.get("outlet_name", "Pump")                   # the outlet's name in the Tapo app
PORT = int(_c.get("port", 8765))
DATA_DIR = os.path.expanduser(_c.get("data_dir", "~/.trench-pump"))
BAND = tuple(_need("jet_band"))                          # x0, y0, x1, y1 in 1280x720 camera pixels (see tools/calibrate.py)
DETECT_THRESHOLD = float(_c.get("detect_threshold", 12))
DROP_FRAC = float(_c.get("drop_percent", 70)) / 100      # stop when the stream falls below this share of the run's peak
MIN_JET = int(_c.get("min_stream", 60))                  # a run whose peak never reaches this counts as "no water"
COOLDOWN_MIN = float(_c.get("rest_minutes", 30))         # rest after an automatic stop
MAX_RUN_MIN = float(_c.get("max_run_minutes", 20))
DAY_BOX = tuple(_c.get("day_box", [440, 640, 320, 560]))  # daylight: area where flowing water ripples, [left, right, top, bottom] in 1280x720 px
DAY_BRIGHTNESS = float(_c.get("day_brightness", 125))   # picture brighter than this (0-255) = daylight mode
AUTO_RESTART_MIN = float(_c.get("auto_restart_minutes", 30))   # when auto-restart is switched on in the dashboard
LAT, LON = _c.get("latitude"), _c.get("longitude")       # optional: rain history and forecast
PLACE = _c.get("place_name", "")

def env(name):
    v = os.environ.get(name)
    if not v: sys.exit("Set the %s environment variable (see README)." % name)
    return v
