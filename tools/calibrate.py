"""Grab one frame from the camera, draw the measuring band on it and print what the detector reads.

    CAMERA_USER=... CAMERA_PASSWORD=... python tools/calibrate.py

Open calibration.jpg and check the blue box sits on the water's path, just past the hose outlet. Run it once with
the pump off (reading should be near 0-25) and once with the pump running (reading should be well above min_stream).
Edit "jet_band" in config.json until both look right.
"""
import os, subprocess, sys, urllib.parse
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import config
from PIL import Image, ImageDraw
from jet import jet_len_720, X0s, Y0s, X1s, Y1s

url = "rtsp://%s:%s@%s:554/stream2" % (urllib.parse.quote(config.env("CAMERA_USER"), safe=""),
                                       urllib.parse.quote(config.env("CAMERA_PASSWORD"), safe=""), config.CAMERA_IP)
out = "calibration.jpg"
r = subprocess.run(["ffmpeg", "-loglevel", "error", "-rtsp_transport", "tcp", "-i", url, "-frames:v", "1", "-vf", "scale=1280:720", "-y", out],
                   capture_output=True, timeout=30)
if r.returncode != 0: sys.exit("Could not read the camera stream: " + r.stderr.decode(errors="ignore")[-200:].replace(config.env("CAMERA_PASSWORD"), "***"))
im = Image.open(out).convert("RGB")
print("stream reading: %d (4K-equivalent px). Stop threshold would be %d%% of the run's peak, minimum peak %d."
      % (jet_len_720(im), round(config.DROP_FRAC * 100), config.MIN_JET))
ImageDraw.Draw(im).rectangle((X0s, Y0s, X1s, Y1s), outline=(0, 200, 255), width=2)
im.save(out); print("saved %s with the band drawn on it" % out)
