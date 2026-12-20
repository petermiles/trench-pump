"""Pump run history in SQLite (kept outside temporary folders so it survives restarts and reboots)."""
import os, sqlite3, threading, time

import config
DB = os.path.join(config.DATA_DIR, "history.db")
_lock = threading.Lock()

def _conn():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, check_same_thread=False)
    c.executescript("""
    CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, start REAL, end REAL, peak INTEGER,
        started_by TEXT, stop_reason TEXT, source TEXT DEFAULT 'live');
    CREATE TABLE IF NOT EXISTS samples(run_id INTEGER, t REAL, jet INTEGER);
    CREATE INDEX IF NOT EXISTS samples_run ON samples(run_id);
    """)
    return c

_c = _conn()
try: _c.execute("ALTER TABLE runs ADD COLUMN clip TEXT"); _c.commit()
except sqlite3.OperationalError: pass

def set_clip(run_id, name):
    with _lock:
        _c.execute("UPDATE runs SET clip=? WHERE id=?", (name, run_id)); _c.commit()

def start(t, started_by):
    with _lock:
        cur = _c.execute("INSERT INTO runs(start, started_by) VALUES(?,?)", (t, started_by)); _c.commit()
        return cur.lastrowid

def sample(run_id, t, jet):
    with _lock:
        _c.execute("INSERT INTO samples VALUES(?,?,?)", (run_id, t, jet)); _c.commit()

def reopen(run_id):
    with _lock:
        _c.execute("UPDATE runs SET end=NULL, stop_reason=NULL WHERE id=?", (run_id,)); _c.commit()

def end(run_id, t, peak, reason):
    with _lock:
        _c.execute("UPDATE runs SET end=?, peak=?, stop_reason=? WHERE id=?", (t, peak, reason, run_id)); _c.commit()

def add_past(start, end, peak, started_by, reason, samples=()):
    with _lock:
        if _c.execute("SELECT 1 FROM runs WHERE abs(start-?)<2", (start,)).fetchone():
            return False
        cur = _c.execute("INSERT INTO runs(start,end,peak,started_by,stop_reason,source) VALUES(?,?,?,?,?,'log')",
                         (start, end, peak, started_by, reason))
        _c.executemany("INSERT INTO samples VALUES(?,?,?)", [(cur.lastrowid, t, j) for t, j in samples])
        _c.commit(); return True

def summary(limit=200):
    now = time.time()
    with _lock:
        rows = _c.execute("SELECT id,start,end,peak,started_by,stop_reason,source,clip FROM runs ORDER BY start DESC LIMIT ?",
                          (limit,)).fetchall()
        samples = {}
        for (rid,) in _c.execute("SELECT id FROM runs ORDER BY start DESC LIMIT 30"):
            samples[rid] = [{"t": t, "jet": j} for t, j in
                            _c.execute("SELECT t,jet FROM samples WHERE run_id=? ORDER BY t", (rid,))]
    runs = [dict(id=r[0], start=r[1], end=r[2], peak=r[3], started_by=r[4], stop_reason=r[5], source=r[6], clip=r[7],
                 duration=(r[2] - r[1]) if r[2] else now - r[1], samples=samples.get(r[0], [])) for r in rows]
    def agg(since):
        rs = [r for r in runs if r["start"] >= since]
        return dict(runs=len(rs), minutes=round(sum(r["duration"] for r in rs) / 60, 1),
                    auto_stops=sum(1 for r in rs if r["stop_reason"] and r["stop_reason"].startswith(("outflow", "no outflow", "can't see", "max run"))))
    chron = sorted(runs, key=lambda r: r["start"])
    for i, r in enumerate(chron):
        s0 = r["start"]
        r["rain_1h"], r["rain_6h"], r["rain_24h"] = (rain_between(s0 - 3600, s0), rain_between(s0 - 6 * 3600, s0),
                                                    rain_between(s0 - 86400, s0))
        prev = chron[i - 1] if i else None
        r["since_prev"] = (s0 - prev["end"]) if prev and prev.get("end") else None   # refill time
    out = dict(runs=runs, last24=agg(now - 86400), last7d=agg(now - 7 * 86400))
    out["last24"]["rain"] = rain_between(now - 86400, now); out["last7d"]["rain"] = rain_between(now - 7 * 86400, now)
    out["rain_hours"] = rain_hours(now - 86400, now + 3 * 3600)    # includes the next few forecast hours
    return out

# ---- weather: hourly rainfall at the configured location (Open-Meteo; past hours are model estimates) ----
import json, urllib.request
WX_URL = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&hourly=precipitation"
          "&precipitation_unit=inch&timezone=UTC&timeformat=unixtime&past_days=7&forecast_days=2" % (config.LAT, config.LON))
with _lock:
    _c.execute("CREATE TABLE IF NOT EXISTS weather(hour REAL PRIMARY KEY, precip REAL, fetched REAL)"); _c.commit()

def refresh_weather():
    if config.LAT is None or config.LON is None: return 0      # no location configured: skip the rain features
    d = json.load(urllib.request.urlopen(urllib.request.Request(WX_URL, headers={"User-Agent": "trench-pump"}), timeout=20))
    h = d["hourly"]; now = time.time()
    with _lock:
        _c.executemany("INSERT OR REPLACE INTO weather VALUES(?,?,?)",
                       [(t, p or 0.0, now) for t, p in zip(h["time"], h["precipitation"])]); _c.commit()
    return len(h["time"])

def rain_between(a, b):
    """Inches of rain in hourly buckets overlapping [a, b). Open-Meteo's value at hour T covers (T-1h, T]."""
    with _lock:
        r = _c.execute("SELECT SUM(precip) FROM weather WHERE hour > ? AND hour < ?", (a, b + 3600)).fetchone()[0]
    return round(r or 0.0, 2)

def rain_hours(a, b):
    with _lock:
        return [{"t": t, "in": p} for t, p in _c.execute("SELECT hour, precip FROM weather WHERE hour>=? AND hour<? ORDER BY hour", (a, b))]
