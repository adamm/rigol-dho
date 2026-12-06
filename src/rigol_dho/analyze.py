"""Analysis of capture CSVs: time_s followed by one voltage column per channel."""

import numpy as np


def load(path):
    """Return (t, {column_name: volts}) from a capture CSV."""
    with open(path) as f:
        names = f.readline().strip().split(",")
    data = np.loadtxt(path, delimiter=",", skiprows=1, ndmin=2)
    return data[:, 0], {n: data[:, i] for i, n in enumerate(names) if i}


def pick(cols, key):
    """Find a column by exact name, channel number (2, CH2) or label (EN)."""
    if key in cols:
        return key
    k = str(key).upper()
    if k.isdigit():
        k = f"CH{k}"
    for name in cols:
        parts = name.upper().split("_")
        if k in parts[:-1]:
            return name
    raise KeyError(f"no column {key!r}; columns are {', '.join(cols)}")


def short(name):
    """CH2_EN_V -> EN, CH1_V -> CH1."""
    parts = name.split("_")
    return parts[1] if len(parts) == 3 else parts[0]


def smooth(t, x, window_s):
    k = max(1, int(round(window_s / (t[1] - t[0]))))
    if k == 1:
        return x
    box = np.ones(k)
    # divide by the samples actually in the window, so the ends aren't pulled towards 0
    return np.convolve(x, box, "same") / np.convolve(np.ones_like(x), box, "same")


def window_stats(t, x, lo, hi):
    m = (t >= lo) & (t < hi)
    return (x[m].mean(), x[m].min(), x[m].max()) if m.any() else (np.nan,) * 3


def timeline(t, cols, step, start=None, end=None):
    """Yield (window_start, {name: (mean, min, max)}) for consecutive windows."""
    start = t[0] if start is None else start
    end = t[-1] if end is None else end
    for a in np.arange(start, end, step):
        yield a, {n: window_stats(t, x, a, a + step) for n, x in cols.items()}


def edges(t, x, level, hyst=0.1, slope="both"):
    """Times x crosses level, with hysteresis so noise near the level counts once.

    slope: rise, fall or both. Returns a list of (time, 'rise'|'fall').
    """
    state = np.where(x > level + hyst / 2, 1, np.where(x < level - hyst / 2, 0, -1))
    known = np.where(state >= 0, np.arange(len(state)), 0)
    np.maximum.accumulate(known, out=known)
    filled = state[known]
    first = np.argmax(filled >= 0)
    change = np.flatnonzero(np.diff(filled[first:])) + first + 1
    out = []
    for i in change:
        kind = "rise" if filled[i] == 1 else "fall"
        if slope in ("both", kind):
            # report where the signal actually passed the level, not where it left the band
            j = i
            while j > 0 and (x[j - 1] > level) == (kind == "rise"):
                j -= 1
            out.append((t[j], kind))
    return out


def values_at(t, cols, when, span=0.0):
    """Mean of each column over [when, when + span], or the sample at when if span is 0."""
    if span <= 0:
        i = min(np.searchsorted(t, when), len(t) - 1)
        return {n: x[i] for n, x in cols.items()}
    return {n: window_stats(t, x, when, when + span)[0] for n, x in cols.items()}


def uart(t, x, baud=115200, threshold=None, bits=8, invert=False):
    """Decode 8N1-style UART from a voltage trace. Returns (bytes, first_start_time, framing_errors).

    Needs about 4+ samples per bit; 10+ is comfortable (115200 baud wants >= 1.25 MSa/s).
    """
    threshold = (x.max() + x.min()) / 2 if threshold is None else threshold
    hi = (x > threshold) != invert
    spb = (1 / baud) / (t[1] - t[0])
    if spb < 3:
        raise ValueError(f"only {spb:.1f} samples per bit; capture at a higher sample rate")
    n = len(hi)
    out, errors, first = bytearray(), 0, None
    i = int(np.argmax(hi))  # wait for idle (high) before looking for start bits
    span = int((bits + 2) * spb)
    while i < n - span:
        if hi[i]:
            nxt = np.argmin(hi[i:])  # next low sample
            if hi[i + nxt]:
                break
            i += nxt
            continue
        mid = lambda k: i + int((k + 0.5) * spb)
        if hi[mid(0)]:  # glitch, not a start bit
            i += 1
            continue
        byte = 0
        for b in range(bits):
            if hi[mid(1 + b)]:
                byte |= 1 << b
        if not hi[mid(1 + bits)]:
            errors += 1
        first = t[i] if first is None else first
        out.append(byte)
        i = mid(1 + bits)
        while i < n and not hi[i]:
            i += 1
    return bytes(out), first, errors
