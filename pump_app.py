"""Trench pump dashboard + dry-run guard (one process, so the guard is always active).

Guard: whenever the Trench Pump outlet is ON, watch the hose outlet on the camera and turn the pump OFF when
the jet drops below DROP_FRAC of this run's peak (2 checks in a row), no jet appears after START_GRACE,
no fresh camera frame for CAM_STALE seconds, the run exceeds MAX_RUN, or this program stops.
Dashboard: http://127.0.0.1:<port> (bound to this computer only). Credentials come from env, never logged.
"""
import asyncio, io, json, os, signal, subprocess, sys, tempfile, threading, time, urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config
from jet import jet_len_720, X0s, X1s, Y0s, Y1s
from kasa import Discover, Credentials
from PIL import Image, ImageDraw
import history as hist
import numpy as np

PLUG, CAM, OUTLET, PORT = config.PLUG_IP, config.CAMERA_IP, config.OUTLET, config.PORT
DROP_FRAC, MIN_JET = config.DROP_FRAC, config.MIN_JET
COOLDOWN = int(config.COOLDOWN_MIN * 60)      # after the stream drops (or never starts), keep the pump off this long
os.makedirs(config.DATA_DIR, exist_ok=True)
COOLDOWN_FILE = os.path.join(config.DATA_DIR, "cooldown_until")
DAY_LUMA = config.DAY_BRIGHTNESS          # scene brightness above this = daylight: measure water movement instead of the jet streak
DAY_BOX = config.DAY_BOX   # x0, x1, y0, y1 (720p): where flowing water ripples in daylight (see tools/calibrate.py)
DAY_SCALE = 40          # movement x40 reads in the same units as the night stream (flowing 80-250, still water under 20)
DAY_GRACE, DAY_LOW_S = 90, 10    # daylight: water takes ~60 s to show; cut after 10 s with no movement
JET_MAX = 300           # readings above this are not water (real streams read up to ~215): glare or texture, ignored
RESUME_MIN, RESUME_STABLE, RESUME_GRACE = 10, 5, 20   # camera loss: wait up to 10 min for the picture, which must be steady for 5 s; 20 s for the stream to ramp up again
AUTO_MIN = int(config.AUTO_RESTART_MIN)           # auto-restart: start the pump again this many minutes after every stop (if switched on)
AUTO_FILE = os.path.join(config.DATA_DIR, "auto_restart.json")
START_GRACE, CAM_STALE, MAX_RUN = 30, 15, int(config.MAX_RUN_MIN * 60)   # CAM_STALE: seconds without a fresh frame before failing safe
POLL_ON, POLL_OFF, FRAME_OFF, FRESH = 1, 2, 0, 3   # seconds: check while on / poll while off / frame refresh while off / max frame age
HERE = os.path.dirname(os.path.abspath(__file__))
RTSP = "rtsp://%s:%s@%s:554/stream1" % (urllib.parse.quote(config.env("CAMERA_USER"), safe=""),
                                         urllib.parse.quote(config.env("CAMERA_PASSWORD"), safe=""), CAM)
RAW = os.path.join(tempfile.gettempdir(), "pump_app_raw.jpg")
LIVE = {k: os.path.join(tempfile.gettempdir(), "pump_app_live_%s.jpg" % k) for k in ("zoom", "full")}

state = dict(mode="night", auto=dict(enabled=False, at=0, minutes=AUTO_MIN), resume=None, pump_on=None, guard="starting", jet=None, peak=None, run_start=None, last_off_reason=None,
             frame_time=None, history=[], log=[], plug_ok=False, cam_ok=None, cooldown_until=0, cam_fps=None,
             settings=dict(drop_pct=int(DROP_FRAC * 100), min_jet=MIN_JET, start_grace=START_GRACE, max_run=MAX_RUN,
                           cooldown_min=int(COOLDOWN // 60), place=config.PLACE,
                           zoom=dict(w=(X1s - X0s) + 60 + 40, h=(Y1s - Y0s) + 90, band=[60, 45, 60 + (X1s - X0s), 45 + (Y1s - Y0s)], scale=3)))
frames = {"full": None, "zoom": None}
lock = threading.Lock()

def log(msg, kind="info"):
    line = time.strftime("%H:%M:%S") + " " + msg
    print(line, flush=True)
    with lock:
        state["log"] = (state["log"] + [{"t": time.time(), "msg": msg, "kind": kind}])[-80:]

class LiveCam:
    """Keeps one 720p stream open; ffmpeg rewrites RAW (atomically) with the newest frame ~4x a second.
    A watchdog restarts ffmpeg if the frame goes stale."""
    def __init__(self):
        self.p = None
        threading.Thread(target=self.watch, daemon=True).start()
    def start(self):
        if self.p and self.p.poll() is None: self.p.kill()
        zx, zy, zw, zh = X0s - ZL, Y0s - ZT, (X1s - X0s) + ZL + ZR, (Y1s - Y0s) + 2 * ZT
        fc = ("[0:v]split=3[a0][b][c0];[a0]fps=5[a];[b]crop=%d:%d:%d:%d,scale=1200:520:flags=bicubic[z];"
              "[c0]fps=10[f]" % (zw, zh, zx, zy))
        img = ["-f", "image2", "-update", "1", "-atomic_writing", "1"]
        self.p = subprocess.Popen(["ffmpeg", "-loglevel", "quiet", "-rtsp_transport", "tcp", "-timeout", "8000000",
                                   "-fflags", "nobuffer", "-flags", "low_delay", "-i", RTSP_LIVE, "-filter_complex", fc,
                                   "-map", "[a]", "-q:v", "3", *img, "-y", RAW,
                                   "-map", "[z]", "-q:v", "4", *img, "-y", LIVE["zoom"],
                                   "-map", "[f]", "-q:v", "5", *img, "-y", LIVE["full"]],
                                  stdin=subprocess.DEVNULL)
        self.started = time.time()
    def age(self):
        try: return time.time() - os.path.getmtime(RAW)
        except OSError: return 1e9
    def count_fps(self):
        last, n, t0 = 0, 0, time.time()
        while True:
            try: m = os.stat(LIVE["zoom"]).st_mtime_ns
            except OSError: m = 0
            if m and m != last:
                n += 1; last = m
                try:
                    with open(LIVE["zoom"], "rb") as f: RING.append((time.time(), f.read()))
                except OSError: pass
            if time.time() - t0 >= 2:
                with lock: state["cam_fps"] = round(n / (time.time() - t0), 1)
                n, t0 = 0, time.time()
            time.sleep(0.004)
    def watch(self):
        threading.Thread(target=self.count_fps, daemon=True).start()
        self.start()
        while True:
            time.sleep(2)
            if (self.p.poll() is not None or self.age() > 6) and time.time() - self.started > 8:
                print(time.strftime("%H:%M:%S"), "camera stream stale — reconnecting", flush=True); self.start()
    def stop(self):
        if self.p and self.p.poll() is None: self.p.terminate()

RTSP_LIVE = RTSP.replace("/stream1", "/stream2")
import collections
RING = collections.deque(maxlen=25 * 14)     # ~14 s of close-up frames at up to 25 fps
CLIP_DIR = os.path.join(config.DATA_DIR, "clips")
CLIP_BEFORE, CLIP_AFTER = 10, 1.5

def save_clip(run_id, cut):
    """Write the frames from CLIP_BEFORE s before the cut to CLIP_AFTER s after it as an MP4; returns the file name."""
    time.sleep(max(0, cut + CLIP_AFTER - time.time()))
    fr = [(t, b) for t, b in list(RING) if cut - CLIP_BEFORE <= t <= cut + CLIP_AFTER]
    if len(fr) < 5:
        log("clip skipped: not enough video in the buffer", "warn"); return None
    fps = max(1.0, (len(fr) - 1) / max(0.1, fr[-1][0] - fr[0][0]))
    os.makedirs(CLIP_DIR, exist_ok=True)
    name = time.strftime("%Y%m%d-%H%M%S", time.localtime(cut)) + "-run%s.mp4" % run_id
    out = os.path.join(CLIP_DIR, name)
    pr = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "image2pipe", "-framerate", "%.2f" % fps, "-i", "-",
                         "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
                         "-movflags", "+faststart", "-y", out], input=b"".join(b for _, b in fr), capture_output=True, timeout=60)
    if pr.returncode != 0:
        log("clip failed: " + pr.stderr.decode(errors="ignore")[-120:], "warn"); return None
    hist.set_clip(run_id, name)
    log("saved %.0f s clip of the shutoff (%s)" % (fr[-1][0] - fr[0][0], name))
    return name
ZL, ZR, ZT = 60, 40, 45    # close-up margins around the measuring band (720p px)
cam = None

class MotionMeter:
    """Daylight flow measure: how much the picture changes, frame to frame, where the outflow ripples."""
    def __init__(self):
        self.vals = collections.deque(maxlen=60); self.prev = None; self.luma = None; self.last_m = 0
        threading.Thread(target=self.run, daemon=True).start()
    def run(self):
        x0, x1, y0, y1 = DAY_BOX
        while True:
            try: m = os.stat(RAW).st_mtime_ns
            except OSError: m = 0
            if m and m != self.last_m:
                self.last_m = m
                try:
                    im = Image.open(RAW); im.load(); g = np.asarray(im.convert("L"), dtype=np.float32)
                    box = g[y0:y1, x0:x1]
                    if self.prev is not None: self.vals.append((time.time(), float(np.abs(box - self.prev).mean())))
                    self.prev = box; self.luma = float(g[200:700, 300:900].mean())
                except Exception: pass
            time.sleep(0.05)
    def score(self):
        now = time.time(); w = [v for t, v in list(self.vals) if now - t <= 2.0]
        if len(w) < 3: return None
        return min(299, int(round(float(np.median(w)) * DAY_SCALE)))
    def is_day(self):
        return (self.luma or 0) > DAY_LUMA
meter = None
state["settings"]["boxes"] = dict(night=[X0s, Y0s, X1s, Y1s], day=[DAY_BOX[0], DAY_BOX[2], DAY_BOX[1], DAY_BOX[3]])

def grab():
    if cam.age() > FRESH:
        return None
    try:
        im = Image.open(RAW); im.load(); im = im.convert("RGB")
    except Exception:
        return None
    n = jet_len_720(im)
    zoom = im.crop((X0s - ZL, Y0s - ZT, X1s + ZR, Y1s + ZT)).resize((1200, 520), Image.LANCZOS)   # hose outlet close-up
    full = im.copy()
    b1, b2 = io.BytesIO(), io.BytesIO()
    full.save(b1, "JPEG", quality=80); zoom.save(b2, "JPEG", quality=85)
    with lock:
        frames["full"], frames["zoom"] = b1.getvalue(), b2.getvalue()
        state["frame_time"] = time.time() - cam.age(); state["cam_ok"] = True
    return n

class Guard:
    def __init__(self):
        self.dev = None; self.wake = asyncio.Event(); self.stop = asyncio.Event()
        self.last_cmd = (None, None, 0)   # (on, reason, time) of the last command this program sent
        try: self.cooldown_until = float(open(COOLDOWN_FILE).read())
        except Exception: self.cooldown_until = 0
        state["cooldown_until"] = self.cooldown_until
        self.override_t = 0; self.run_override = False   # dashboard 'Start anyway' during the rest
        self.cut_t = 0
        try: a = json.load(open(AUTO_FILE)); self.auto_on, self.auto_at = bool(a.get("enabled")), float(a.get("at", 0))
        except Exception: self.auto_on, self.auto_at = False, 0
        self._auto_warned = False
        self.cancel_resume = False; self.resuming = False
        self.test_until = 0; self._implausible_logged = False
        self.mode = "night"   # supervised calibration run: flow cutoff off until test_until
        self.publish_auto()

    def publish_auto(self):
        with lock: state["auto"] = dict(enabled=self.auto_on, at=self.auto_at, minutes=AUTO_MIN)
        try:
            os.makedirs(os.path.dirname(AUTO_FILE), exist_ok=True)
            with open(AUTO_FILE, "w") as f: json.dump(dict(enabled=self.auto_on, at=self.auto_at), f)
        except OSError: pass

    def set_auto(self, enabled):
        self.auto_on = bool(enabled)
        if not self.auto_on: self.auto_at = 0
        elif not self.auto_at and state["pump_on"] is False: self.auto_at = time.time() + AUTO_MIN * 60
        self._auto_warned = False; self.publish_auto()
        log("auto-restart %s" % ("on: the pump starts again %d min after every stop" % AUTO_MIN if self.auto_on else "off: the pump only starts when you start it"))

    def start_cooldown(self):
        self.cooldown_until = time.time() + COOLDOWN
        os.makedirs(os.path.dirname(COOLDOWN_FILE), exist_ok=True)
        open(COOLDOWN_FILE, "w").write(str(self.cooldown_until))
        with lock: state["cooldown_until"] = self.cooldown_until
        log("cooldown: pump stays off until %s" % time.strftime("%-I:%M %p", time.localtime(self.cooldown_until)), "warn")

    def cooldown_left(self):
        return max(0, self.cooldown_until - time.time())

    async def connect(self):
        self.dev = await Discover.discover_single(PLUG, credentials=Credentials(config.env("TAPO_EMAIL"), config.env("TAPO_PASSWORD")))
        await self.dev.update()

    def outlet(self):
        return next(c for c in self.dev.children if c.alias == OUTLET)

    async def set_pump(self, on, reason):
        for _ in range(5):
            try:
                o = self.outlet()
                await (o.turn_on() if on else o.turn_off()); await self.dev.update()
                if self.outlet().is_on == on:
                    self.last_cmd = (on, reason, time.time())
                    if not on: self.cut_t = time.time()
                    with lock:
                        state["pump_on"] = on
                        if not on: state["last_off_reason"] = reason
                    log(("PUMP ON: " if on else "PUMP OFF: ") + reason, "on" if on else "off")
                    if not on and reason.startswith(("outflow dropped", "no outflow")):
                        self.start_cooldown()
                    if not on and "from dashboard" not in reason:
                        notify("Pump shut off automatically", reason[0].upper() + reason[1:] + " at " + time.strftime("%-I:%M %p"))
                    self.wake.set(); return True
            except Exception as e:
                log("pump command retry: " + type(e).__name__, "warn")
                try: await self.connect()
                except Exception: pass
            await asyncio.sleep(2)
        log("COULD NOT TURN PUMP " + ("ON" if on else "OFF") + " — check it manually", "error")
        if not on: notify("COULD NOT TURN THE PUMP OFF", "The plug isn't responding. Check the pump now.")
        return False

    async def sleep(self, s):
        self.wake.clear()
        try: await asyncio.wait_for(self.wake.wait(), s)
        except asyncio.TimeoutError: pass

    async def run(self):
        while not self.stop.is_set():        # keep trying if the plug is unreachable at startup (Wi-Fi still coming up, etc.)
            try: await self.connect(); break
            except Exception as e:
                log("can't reach the plug at %s yet (%s); retrying" % (PLUG, type(e).__name__), "warn")
                with lock: state["guard"] = "waiting for the plug"
                try: await asyncio.wait_for(self.stop.wait(), 10)
                except asyncio.TimeoutError: pass
        if self.stop.is_set(): return
        with lock: state["guard"] = "watching"; state["plug_ok"] = True
        log("guard started; watching " + OUTLET)
        run_start = None; peak = 0; low = fails = 0; last_frame = 0; run_id = None
        paused = None; fresh_since = 0; resume_until = 0   # camera-loss resume bookkeeping
        def close_run():
            on, reason, t = self.last_cmd
            why = reason if (on is False and time.time() - t < 15) else "turned off outside the dashboard (Tapo app or schedule)"
            hist.end(run_id, time.time(), peak, why)
        try:
            while not self.stop.is_set():
                try:
                    await self.dev.update(); is_on = self.outlet().is_on
                    with lock: state["pump_on"] = is_on; state["plug_ok"] = True
                except Exception as e:
                    with lock: state["plug_ok"] = False
                    log("plug read failed: " + type(e).__name__, "warn")
                    try: await self.connect()
                    except Exception: pass
                    await self.sleep(POLL_ON); continue

                if not is_on:
                    self.test_until = 0
                    on_, why_, t_ = self.last_cmd
                    if run_start and on_ is False and time.time() - t_ < 15 and str(why_).startswith("can't see the outflow") and time.time() - run_start < MAX_RUN:
                        paused = dict(t=time.time(), run_id=run_id, peak=peak, ran=time.time() - run_start)
                        self.cancel_resume = False; self.resuming = False; fresh_since = 0
                        hist.end(run_id, paused["t"], peak, "camera picture lost: pump cut for safety (resumes when the picture is back)")
                        with lock: state["resume"] = dict(until=paused["t"] + RESUME_MIN * 60); state["run_start"] = None
                        log("camera picture lost: pump is off for safety; it turns back on when the picture returns (waits up to %d min)" % RESUME_MIN, "warn")
                        run_start = None; low = fails = 0
                    if run_start:
                        log("run ended after %ds, peak jet %d px" % (time.time() - run_start, peak))
                        cut = self.cut_t if time.time() - self.cut_t < 10 else time.time() - 2   # off from elsewhere: noticed ~2 s late
                        threading.Thread(target=save_clip, args=(run_id, cut), daemon=True).start()
                        close_run(); run_id = None; self.run_override = False
                        last_frame = 0          # show the hose right away after the pump stops
                        if self.auto_on:
                            self.auto_at = time.time() + AUTO_MIN * 60; self._auto_warned = False; self.publish_auto()
                            log("auto-restart: the pump starts again at %s (turn it off on the dashboard to stop that)" % time.strftime("%-I:%M %p", time.localtime(self.auto_at)))
                    run_start = None; low = fails = 0
                    with lock: state["run_start"] = None
                    if time.time() - last_frame > FRAME_OFF:
                        last_frame = time.time()
                        n = await asyncio.to_thread(grab)
                        with lock:
                            if n is None: state["cam_ok"] = False
                            else: state["jet"] = n
                            state["mode"] = "day" if meter.is_day() else "night"
                            if n is not None and state["mode"] == "day": state["jet"] = meter.score()
                    if paused:
                        if self.cancel_resume:
                            paused = None; run_id = None; fresh_since = 0
                            with lock: state["resume"] = None
                            log("resume cancelled: you used the pump controls")
                        elif time.time() - paused["t"] > RESUME_MIN * 60:
                            log("camera picture still missing after %d min: the run is not resumed" % RESUME_MIN, "warn")
                            notify("Pump stays off", "The camera picture hasn't come back in %d minutes, so the run was not resumed." % RESUME_MIN)
                            paused = None; run_id = None; fresh_since = 0
                            with lock: state["resume"] = None
                            if self.auto_on: self.auto_at = time.time() + AUTO_MIN * 60; self.publish_auto()
                        else:
                            pic_ok = state["cam_ok"] is True and cam.age() <= FRESH
                            fresh_since = (fresh_since or time.time()) if pic_ok else 0
                            if fresh_since and time.time() - fresh_since >= RESUME_STABLE and self.cooldown_left() <= 0:
                                self.resuming = True
                                log("camera picture is back: resuming the run", "on")
                                if await self.set_pump(True, "resume: camera picture is back"):
                                    notify("Pump resumed", "The camera picture is back, so the run continues.")
                                else: self.resuming = False; fresh_since = 0
                    if self.auto_on and self.auto_at and time.time() >= self.auto_at and self.cooldown_left() <= 0:
                        if cam.age() <= FRESH and state["cam_ok"] is not False:
                            self.auto_at = 0; self.publish_auto(); self._auto_warned = False
                            log("auto-restart: starting the pump, %d min after the last stop" % AUTO_MIN, "on")
                            if await self.set_pump(True, "auto-restart %d min after the last stop" % AUTO_MIN):
                                notify("Pump restarted automatically", "Started %d minutes after the last stop. The guard is watching it." % AUTO_MIN)
                            else:
                                self.auto_at = time.time() + 300; self.publish_auto()   # plug didn't answer: try again in 5 minutes
                        elif not self._auto_warned:
                            self._auto_warned = True; log("auto-restart is waiting: can't see the camera picture yet", "warn")
                    await self.sleep(POLL_OFF); continue

                if self.cooldown_left() > 0 and not self.run_override and time.time() - self.override_t > 15:
                    await self.set_pump(False, "kept off: cooldown, %d min left" % (self.cooldown_left() // 60 + 1))
                    continue
                if not run_start:
                    self.run_override = time.time() - self.override_t < 15
                    run_start, peak, low, fails = time.time(), 0, 0, 0
                    self._implausible_logged = False
                    resumed = bool(paused and self.resuming)
                    if resumed: run_start -= paused["ran"]; peak = paused["peak"]
                    if not resumed: self.mode = "day" if meter.is_day() else "night"
                    with lock: state["mode"] = self.mode
                    on, why_on, t = self.last_cmd
                    if self.auto_at: self.auto_at = 0; self.publish_auto()   # the pump is running: nothing left to schedule
                    if resumed:
                        run_id = paused["run_id"]; hist.reopen(run_id); resume_until = time.time() + RESUME_GRACE
                    else:
                        run_id = hist.start(run_start, ("auto-restart" if str(why_on).startswith("auto-restart") else "dashboard") if (on and time.time() - t < 15) else "Tapo app or schedule")
                    with lock:
                        state["run_start"] = run_start; state["peak"] = peak; state["resume"] = None
                        if not resumed: state["history"] = []
                    paused = None; self.resuming = False
                    log(("run resumed after the camera picture came back — watching the outflow" if resumed else "pump came ON — watching the outflow") + (" (daylight: measuring water movement)" if self.mode == "day" else ""), "on")
                elapsed = time.time() - run_start

                n = await asyncio.to_thread(grab); last_frame = time.time()
                if n is None:
                    with lock: state["cam_ok"] = False
                    if not fails: log("camera picture is stale — waiting for it to recover", "warn")
                    fails = 1
                    if cam.age() > CAM_STALE: await self.set_pump(False, "can't see the outflow on the camera")
                    else: await self.sleep(POLL_ON)
                    continue
                if self.mode == "day":
                    n = meter.score()
                    if n is None: n = 0
                if self.test_until:     # supervised calibration run: record readings, no flow cutoff (camera-loss and time limits still apply)
                    fails = 0; hist.sample(run_id, time.time(), n)
                    with lock:
                        state["jet"] = n; state["history"] = (state["history"] + [{"s": round(elapsed), "jet": n}])[-400:]
                    if time.time() >= self.test_until:
                        self.test_until = 0; await self.set_pump(False, "calibration test run finished")
                    else: await self.sleep(POLL_ON)
                    continue
                if self.mode == "night" and n > JET_MAX:
                    fails = 0
                    with lock: state["jet"] = n
                    if not self._implausible_logged:
                        self._implausible_logged = True
                        log("ignoring impossible stream readings (%d px; real water reads up to about 215): glare or texture, not water" % n, "warn")
                    if elapsed > MAX_RUN:
                        await self.set_pump(False, "max run time (%d min) reached" % (MAX_RUN // 60)); continue
                    if elapsed > START_GRACE and peak < MIN_JET and time.time() > resume_until:
                        await self.set_pump(False, "no outflow after startup (dry start?)"); continue
                    await self.sleep(POLL_ON); continue
                fails = 0; peak = max(peak, n)
                hist.sample(run_id, time.time(), n)
                with lock:
                    state["jet"], state["peak"] = n, peak
                    state["history"] = (state["history"] + [{"s": round(elapsed), "jet": n}])[-400:]

                if elapsed > MAX_RUN:
                    await self.set_pump(False, "max run time (%d min) reached" % (MAX_RUN // 60)); continue
                grace = DAY_GRACE if self.mode == "day" else START_GRACE
                if elapsed > grace and peak < MIN_JET and time.time() > resume_until:
                    await self.set_pump(False, "no outflow after startup (dry start?)"); continue
                if self.mode == "day":
                    if peak >= MIN_JET and n < MIN_JET and time.time() > resume_until:
                        low += 1
                        if low >= DAY_LOW_S:
                            await self.set_pump(False, "outflow dropped: no water movement for %d s (peak %d)" % (DAY_LOW_S, peak)); continue
                    else:
                        low = 0
                elif peak >= MIN_JET and (n < peak * DROP_FRAC or n < MIN_JET) and time.time() > resume_until:
                    low += 1
                    if low >= 2:
                        await self.set_pump(False, "outflow dropped to %d px from peak %d" % (n, peak)); continue
                else:
                    low = 0
                await self.sleep(POLL_ON)
        finally:
            try:
                await self.dev.update()
                if self.outlet().is_on: await self.set_pump(False, "dashboard stopping — failing safe")
            except Exception as e:
                log("final safety check failed: %s — check the pump manually" % type(e).__name__, "error")
            if run_id: close_run()
            with lock: state["guard"] = "stopped"
            log("guard stopped")

APPDIR = config.DATA_DIR
STATIC = os.path.join(HERE, "static")
PUSH_FILE = os.path.join(APPDIR, "push_subs.json")
VAPID_PEM = os.path.join(APPDIR, "vapid_private.pem")
def _vapid_public():
    """Phone-alert keys are generated on first run and kept in the data folder (never committed)."""
    try:
        import base64
        from py_vapid import Vapid
        from cryptography.hazmat.primitives import serialization
        if not os.path.exists(VAPID_PEM):
            v = Vapid(); v.generate_keys(); v.save_key(VAPID_PEM); os.chmod(VAPID_PEM, 0o600)
        pub = Vapid.from_file(VAPID_PEM).public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        return base64.urlsafe_b64encode(pub).rstrip(b"=").decode()
    except Exception as e:
        print("phone alerts unavailable:", type(e).__name__, flush=True); return ""
VAPID_PUB = _vapid_public()
push_lock = threading.Lock()
def load_subs():
    try: return json.load(open(PUSH_FILE))
    except Exception: return []
def save_subs(subs):
    os.makedirs(APPDIR, exist_ok=True)
    with open(PUSH_FILE, "w") as f: json.dump(subs, f)
    os.chmod(PUSH_FILE, 0o600)
def push_all(title, body, tag="pump"):
    """Phone push to every subscribed device. Dead subscriptions (app deleted, address changed) are dropped."""
    def run():
        try: from pywebpush import webpush, WebPushException
        except Exception as e: log("push unavailable: %s" % type(e).__name__, "warn"); return
        with push_lock:
            subs = load_subs(); keep = []; sent = 0
            for sub in subs:
                try:
                    webpush(subscription_info=sub, data=json.dumps({"title": title, "body": body, "tag": tag}),
                            vapid_private_key=VAPID_PEM, vapid_claims={"sub": "mailto:trench-pump@example.com"}, ttl=3600, timeout=10)
                    keep.append(sub); sent += 1
                except WebPushException as e:
                    code = getattr(e.response, "status_code", None)
                    if code in (404, 410): log("phone alert: dropped an expired device")
                    else: keep.append(sub); log("phone alert failed (%s)" % (code or type(e).__name__), "warn")
                except Exception as e: keep.append(sub); log("phone alert failed (%s)" % type(e).__name__, "warn")
            if len(keep) != len(subs): save_subs(keep)
            if sent: log("phone alert sent to %d device%s" % (sent, "" if sent == 1 else "s"))
    threading.Thread(target=run, daemon=True).start()

def notify(title, msg):
    """macOS notification with sound (Notification Center, so it also shows on a locked screen), plus a phone push."""
    push_all(title, msg)
    q = lambda t: t.replace("\\", "").replace('"', "'")
    try:
        if sys.platform == "darwin":
            cmd = ["osascript", "-e", 'display notification "%s" with title "Trench pump" subtitle "%s" sound name "Glass"' % (q(msg), q(title))]
        else:
            cmd = ["notify-send", "Trench pump: " + title, msg]
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception: pass


# ---- remote access login (used when the dashboard is reached through a tunnel) ----
import hashlib, hmac, secrets, urllib.parse as up
PASSCODE = os.environ.get("DASHBOARD_PASSCODE", "")
SESS_FILE = os.path.join(config.DATA_DIR, "sessions.json")
SESSION_DAYS = 30
try: SESSIONS = json.load(open(SESS_FILE))          # sha256(token) -> expiry
except Exception: SESSIONS = {}
FAILS = []
def _save_sessions():
    os.makedirs(os.path.dirname(SESS_FILE), exist_ok=True)
    json.dump({k: v for k, v in SESSIONS.items() if v > time.time()}, open(SESS_FILE, "w"))
LOGIN_HTML = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Trench pump</title><style>
html{background:#18231f;color:#e4ece7;font:16px/1.5 -apple-system,system-ui,sans-serif}body{margin:0;display:grid;place-items:center;min-height:100vh}
form{width:min(340px,88vw)}h1{font-size:22px;font-weight:600;margin:0 0 4px}p{color:#8fa59a;margin:0 0 20px;font-size:14px}
input{width:100%;box-sizing:border-box;font:inherit;padding:13px 14px;border-radius:10px;border:1px solid #2c3d36;background:#22302a;color:#e4ece7}
input:focus{outline:2px solid #7cc6e8;outline-offset:1px}
button{margin-top:12px;width:100%;font:600 16px/1 inherit;padding:14px;border:0;border-radius:10px;background:#7cc6e8;color:#0b2230;cursor:pointer}
.err{color:#e36f5a;font-size:14px;margin-top:10px}</style></head><body>
<form method="post" action="/login"><h1>Trench pump</h1><p>Enter the dashboard passcode to see the camera and control the pump.</p>
<input type="password" name="passcode" autocomplete="current-password" aria-label="Passcode" autofocus required>
<button type="submit">Open dashboard</button>{ERR}</form></body></html>"""

guard = None; loop = None

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    def log_message(self, *a): pass
    def send(self, code, body, ctype):
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(body)
    def is_remote(self):
        host = (self.headers.get("Host") or "").lower()
        return bool(self.headers.get("Cf-Connecting-Ip")) or host not in ("127.0.0.1:%d" % PORT, "localhost:%d" % PORT)
    def authed(self):
        if not self.is_remote(): return True
        c = self.headers.get("Cookie") or ""
        for part in c.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "tp_session" and v:
                exp = SESSIONS.get(hashlib.sha256(v.encode()).hexdigest())
                if exp and exp > time.time(): return True
        return False
    def login_page(self, err=""):
        self.send(401 if err else 200, LOGIN_HTML.replace("{ERR}", ('<div class="err">%s</div>' % err) if err else "").encode(), "text/html; charset=utf-8")
    def do_GET(self):
        p = self.path.split("?")[0]
        if self.is_remote() and not PASSCODE:
            return self.send(503, b"Remote access is off: no dashboard passcode is set on the computer running it.", "text/plain")
        if p == "/login":
            return self.login_page()
        if p in ("/sw.js", "/manifest.webmanifest") or p.startswith("/pwa/"):
            name = os.path.basename(p); path = os.path.join(STATIC, "pwa", name)
            ct = {"js": "text/javascript", "webmanifest": "application/manifest+json", "png": "image/png"}.get(name.rsplit(".", 1)[-1])
            if not ct or not os.path.isfile(path): return self.send(404, b"not found", "text/plain")
            return self.send(200, open(path, "rb").read(), ct)
        if not self.authed():
            if p == "/":
                self.send_response(302); self.send_header("Location", "/login"); self.end_headers(); return
            return self.send(401, b"login required", "text/plain")
        if p == "/":
            with open(os.path.join(STATIC, "index.html"), "rb") as f: self.send(200, f.read(), "text/html; charset=utf-8")
        elif p == "/api/status":
            with lock:
                s = dict(state); s["now"] = time.time()
                s["elapsed"] = (time.time() - s["run_start"]) if s["run_start"] else None
            self.send(200, json.dumps(s).encode(), "application/json")
        elif p == "/api/push/key":
            self.send(200, json.dumps({"key": VAPID_PUB, "devices": len(load_subs())}).encode(), "application/json")
        elif p == "/api/history":
            self.send(200, json.dumps(hist.summary()).encode(), "application/json")
        elif p in ("/live/zoom.mjpg", "/live/full.mjpg"):
            path = LIVE["zoom" if "zoom" in p else "full"]
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store"); self.end_headers()
            last = 0
            try:
                while not guard.stop.is_set():
                    try: m = os.path.getmtime(path)
                    except OSError: m = 0
                    if m and m != last:
                        last = m
                        with open(path, "rb") as f: b = f.read()
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(b) + b + b"\r\n")
                        self.wfile.flush()
                    time.sleep(0.012)
            except (BrokenPipeError, ConnectionResetError): pass
        elif p.startswith("/clips/"):
            name = os.path.basename(p)
            path = os.path.join(CLIP_DIR, name)
            if not name.endswith(".mp4") or not os.path.isfile(path): return self.send(404, b"no such clip", "text/plain")
            data = open(path, "rb").read(); rng = self.headers.get("Range")
            if rng and rng.startswith("bytes="):
                a, _, b = rng[6:].partition("-"); a = int(a or 0); b = int(b) if b else len(data) - 1; b = min(b, len(data) - 1)
                self.send_response(206); self.send_header("Content-Range", "bytes %d-%d/%d" % (a, b, len(data)))
                self.send_header("Content-Type", "video/mp4"); self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(b - a + 1)); self.end_headers(); self.wfile.write(data[a:b + 1])
            else:
                self.send_response(200); self.send_header("Content-Type", "video/mp4"); self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
        elif p in ("/frame.jpg", "/zoom.jpg"):
            with lock: b = frames["full" if p == "/frame.jpg" else "zoom"]
            self.send(200, b, "image/jpeg") if b else self.send(404, b"", "text/plain")
        else: self.send(404, b"not found", "text/plain")
    def do_POST(self):
        if self.path == "/login":
            if not self.is_remote(): self.send_response(302); self.send_header("Location", "/"); self.end_headers(); return
            if not PASSCODE: return self.send(503, b"no passcode set", "text/plain")
            now = time.time(); FAILS[:] = [t for t in FAILS if now - t < 600]
            if len(FAILS) >= 5: return self.login_page("Too many wrong tries. Wait 10 minutes and try again.")
            form = up.parse_qs(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 4096)).decode(errors="ignore"))
            if hmac.compare_digest((form.get("passcode", [""])[0]).encode(), PASSCODE.encode()):
                tok = secrets.token_urlsafe(32)
                SESSIONS[hashlib.sha256(tok.encode()).hexdigest()] = now + SESSION_DAYS * 86400; _save_sessions()
                log("remote login from %s" % (self.headers.get("Cf-Connecting-Ip") or "unknown"), "warn")
                self.send_response(302); self.send_header("Location", "/")
                self.send_header("Set-Cookie", "tp_session=%s; Max-Age=%d; Path=/; HttpOnly; Secure; SameSite=Strict" % (tok, SESSION_DAYS * 86400))
                self.end_headers(); return
            FAILS.append(now); log("wrong remote passcode attempt from %s" % (self.headers.get("Cf-Connecting-Ip") or "unknown"), "warn")
            return self.login_page("That passcode isn't right.")
        host = self.headers.get("Host") or ""
        if self.path in ("/api/push/subscribe", "/api/push/test", "/api/push/unsub"):
            ok_origin = self.headers.get("Origin", "http://127.0.0.1:%d" % PORT) in ("http://127.0.0.1:%d" % PORT, "http://localhost:%d" % PORT) + ((("https://" + host),) if self.is_remote() else ())
            if not self.authed() or not ok_origin: return self.send(403, b"forbidden", "text/plain")
            try: body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 8192)) or b"{}")
            except Exception: return self.send(400, b"bad request", "text/plain")
            if self.path == "/api/push/test":
                push_all("Test alert", "Phone alerts are working. You'll get one like this whenever the guard shuts the pump off.", "test")
                return self.send(200, b'{"ok":true}', "application/json")
            ep = (body.get("subscription") or {}).get("endpoint") or body.get("endpoint")
            if not ep or not ep.startswith("https://"): return self.send(400, b"bad subscription", "text/plain")
            with push_lock:
                subs = [x for x in load_subs() if x.get("endpoint") != ep]
                if self.path == "/api/push/subscribe":
                    if ep not in [z.get("endpoint") for z in load_subs()]: log("phone alerts turned on for a device")
                    subs.append(body["subscription"])
                else: log("phone alerts turned off for a device")
                save_subs(subs)
            return self.send(200, json.dumps({"ok": True, "devices": len(subs)}).encode(), "application/json")
        allowed = ("http://127.0.0.1:%d" % PORT, "http://localhost:%d" % PORT) + ((("https://" + host),) if self.is_remote() else ())
        if self.path == "/api/testrun":      # supervised calibration run; only from this computer
            if self.is_remote() or self.headers.get("Origin", "http://127.0.0.1:%d" % PORT) not in allowed: return self.send(403, b"forbidden", "text/plain")
            try: secs = max(10, min(120, int(json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 256)) or b"{}").get("seconds", 60))))
            except Exception: return self.send(400, b"bad request", "text/plain")
            guard.cancel_resume = True; guard.override_t = time.time(); guard.test_until = time.time() + secs
            log("calibration test run: flow cutoff off for %d s (camera-loss cutoff still on)" % secs, "warn")
            fut = asyncio.run_coroutine_threadsafe(guard.set_pump(True, "calibration test run (%d s)" % secs), loop)
            try: ok = fut.result(timeout=30)
            except Exception: ok = False
            if not ok: guard.test_until = 0
            return self.send(200 if ok else 500, json.dumps({"ok": ok}).encode(), "application/json")
        if self.path == "/api/auto":
            if not self.authed() or self.headers.get("Origin", "http://127.0.0.1:%d" % PORT) not in allowed: return self.send(403, b"forbidden", "text/plain")
            try: guard.set_auto(json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 1024)) or b"{}").get("enabled"))
            except Exception: return self.send(400, b"bad request", "text/plain")
            return self.send(200, b'{"ok":true}', "application/json")
        if self.path != "/api/pump" or not self.authed() or self.headers.get("Origin", "http://127.0.0.1:%d" % PORT) not in allowed:
            return self.send(403, b"forbidden", "text/plain")
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        on = bool(body.get("on"))
        guard.cancel_resume = True      # using the controls ends any pending camera-loss resume
        if on and guard.cooldown_left() > 0 and body.get("override"):
            guard.override_t = time.time()
        elif on and guard.cooldown_left() > 0:
            return self.send(409, json.dumps({"ok": False, "cooldown": guard.cooldown_left()}).encode(), "application/json")
        why = "turned on from dashboard during the rest" if (on and body.get("override") and guard.cooldown_left() > 0) else "turned " + ("on" if on else "off") + " from dashboard"
        fut = asyncio.run_coroutine_threadsafe(guard.set_pump(on, why), loop)
        try: ok = fut.result(timeout=30)
        except Exception: ok = False
        self.send(200 if ok else 500, json.dumps({"ok": ok}).encode(), "application/json")

async def main():
    global guard, loop
    global cam
    cam = LiveCam()
    global meter
    meter = MotionMeter()
    def weather_loop():
        while True:
            try: hist.refresh_weather()
            except Exception as e: print(time.strftime("%H:%M:%S"), "weather refresh failed:", type(e).__name__, flush=True)
            time.sleep(20 * 60)
    threading.Thread(target=weather_loop, daemon=True).start()
    loop = asyncio.get_running_loop(); guard = Guard()
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP): loop.add_signal_handler(s, guard.stop.set)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log("dashboard at http://127.0.0.1:%d" % PORT)
    stopper = asyncio.create_task(guard.stop.wait())
    task = asyncio.create_task(guard.run())
    await asyncio.wait({stopper, task}, return_when=asyncio.FIRST_COMPLETED)
    guard.stop.set(); guard.wake.set(); await task
    srv.shutdown(); cam.stop()

asyncio.run(main())
