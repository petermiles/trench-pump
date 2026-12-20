"""Measures how far the water stream reaches from the hose outlet, in a band of the 720p camera image.
Result is in "4K-equivalent" pixels (x3) so the thresholds read the same on any camera."""
import numpy as np
import config

X0s, Y0s, X1s, Y1s = config.BAND

def jet_len_720(img, T=None):
    T = config.DETECT_THRESHOLD if T is None else T
    g = np.asarray(img.convert("L"), dtype=float)[Y0s:Y1s, X0s:X1s]
    prof = np.percentile(g, 97, axis=0) - np.median(g, axis=0)    # bright streak against the column background
    prof = np.convolve(prof, np.ones(3) / 3, mode="same"); n = 0
    for v in prof > T:                                           # contiguous run outward from the nozzle
        if v: n += 1
        elif n > 5: break
    return n * 3
