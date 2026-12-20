"""Grab one frame from the camera, draw the measuring band on it and print what the detector reads.

    CAMERA_USER=... CAMERA_PASSWORD=... python tools/calibrate.py

Open calibration.jpg and check the blue box (night) sits on the water's path, just past the hose outlet, and the
yellow box (day) covers the area where the outflow ripples. Run it once with
the pump off (reading should be near 0-25) and once with the pump running (reading should be well above min_stream).
Edit "jet_band" and "day_box" in config.json until both look right. The day reading compares two frames
half a second apart: under about 20 means still, well above 60 means water is flowing.
"""
import os, subprocess, sys, time, urllib.parse
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import config
from PIL import Image, ImageDraw
from jet import jet_len_720, X0s, Y0s, X1s, Y1s

url = "rtsp://%s:%s@%s:554/stream2" % (urllib.parse.quote(config.env("CAMERA_USER"), safe=""),
                                       urllib.parse.quote(config.env("CAMERA_PASSWORD"), safe=""), config.CAMERA_IP)
out = "calibration.jpg"
r = subprocess.run(["ffmpeg", "-loglevel", "error", "-rtsp_transport", "tcp", "-i", url, "-frames:v", "6", "-vf", "fps=4,scale=1280:720",
                    "-y", "calibration_%d.jpg"], capture_output=True, timeout=30)
if r.returncode != 0: sys.exit("Could not read the camera stream: " + r.stderr.decode(errors="ignore")[-200:].replace(config.env("CAMERA_PASSWORD"), "***"))
shots = [Image.open("calibration_%d.jpg" % i).convert("RGB") for i in range(1, 7) if os.path.exists("calibration_%d.jpg" % i)]
for i in range(1, 7):
    if os.path.exists("calibration_%d.jpg" % i): os.remove("calibration_%d.jpg" % i)
im = shots[-1]
dx0, dx1, dy0, dy1 = config.DAY_BOX
g = [np.asarray(s.convert("L"), dtype=np.float32) for s in shots]
moves = [float(np.abs(g[i][dy0:dy1, dx0:dx1] - g[i - 1][dy0:dy1, dx0:dx1]).mean()) * 40 for i in range(1, len(g))]
bright = float(g[-1][200:700, 300:900].mean())
print("picture brightness %.0f: the guard would use %s mode (day above %.0f)" % (bright, "DAY" if bright > config.DAY_BRIGHTNESS else "NIGHT", config.DAY_BRIGHTNESS))
print("day water-movement reading: %.0f (still water reads under about 20; flowing water well above %d)" % (float(np.median(moves)) if moves else 0, config.MIN_JET))
print("night stream reading: %d (4K-equivalent px). Stop threshold would be %d%% of the run's peak, minimum peak %d."
      % (jet_len_720(im), round(config.DROP_FRAC * 100), config.MIN_JET))
d = ImageDraw.Draw(im)
d.rectangle((X0s, Y0s, X1s, Y1s), outline=(0, 200, 255), width=3)
d.rectangle((dx0, dy0, dx1, dy1), outline=(255, 216, 74), width=4)
im.save(out); print("saved %s: blue = night band, yellow = day area" % out)
