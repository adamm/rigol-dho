#!/usr/bin/env -S uv run -q
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy"]
# ///
"""Decode 8N1 UART from one column of a scope capture CSV (time_s first).

    decode_uart.py FILE.csv COLUMN [--baud 115200] [--threshold V] [--start S] [--end S] [--invert]

COLUMN is a 0-based column index (time_s is 0, so 3 is the third channel) or a header name.
Prints the decoded text; byte count, first start-bit time and framing errors go to stderr.
Needs about 10 samples per bit (115200 baud: >= 1.25 MSa/s); fewer than 3 is refused.
Same algorithm as rigol_dho.analyze.uart in ~/git/rigol-dho.
"""

import argparse
import sys

import numpy as np


def uart(t, x, baud=115200, threshold=None, bits=8, invert=False):
    threshold = (x.max() + x.min()) / 2 if threshold is None else threshold
    hi = (x > threshold) != invert
    spb = (1 / baud) / (t[1] - t[0])
    if spb < 3:
        sys.exit(f"only {spb:.1f} samples per bit; capture at a higher sample rate")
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


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv")
    ap.add_argument("column")
    ap.add_argument("--baud", type=float, default=115200)
    ap.add_argument("--threshold", type=float)
    ap.add_argument("--start", type=float, help="seconds")
    ap.add_argument("--end", type=float, help="seconds")
    ap.add_argument("--invert", action="store_true", help="idle-low line")
    args = ap.parse_args()

    with open(args.csv) as f:
        names = f.readline().strip().split(",")
    col = int(args.column) if args.column.isdigit() else names.index(args.column)
    t, x = np.loadtxt(args.csv, delimiter=",", skiprows=1, usecols=(0, col)).T
    m = np.ones(len(t), bool)
    if args.start is not None:
        m &= t >= args.start
    if args.end is not None:
        m &= t <= args.end
    data, first, errors = uart(t[m], x[m], args.baud, args.threshold, invert=args.invert)
    where = f"from {first * 1e3:.3f} ms" if first is not None else "no start bits found"
    print(f"{len(data)} bytes {where}, {errors} framing errors ({names[col]})", file=sys.stderr)
    print(data.decode("ascii", "replace"))


if __name__ == "__main__":
    main()
