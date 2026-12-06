"""dho: command line for Rigol DHO800/DHO900 scopes.

Scope commands (need the scope; quit EEZ Studio first):
  dho show                                  print settings
  dho capture -n name [--raw] [-c 1,2] [-l 1=GPIO0,2=EN]
  dho arm --source 2 --level 1.5 [--timebase 50ms --pre 150ms] [--wait -n name]
  dho wait -n name                          wait for an armed scope, then capture --raw
  dho run | stop | single | force | auto
  dho send ':CHAN1:SCAL 0.5' ':CHAN1:SCAL?'

Analysis commands (work on a capture CSV, no scope needed):
  dho timeline file.csv [--step 20ms --start=-40ms --end 500ms]
  dho edges file.csv EN --level 1.5         crossings, with every channel's value at each
  dho at file.csv 522ms 600ms               every channel's value at given times
  dho uart file.csv TX [--baud 115200]      decode a serial line from a probed TX pin
"""

import argparse
import json
import sys
from pathlib import Path

UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0, "ks": 1e3}
COUNTS = {"k": 1e3, "M": 1e6}


def seconds(text):
    """'50ms' -> 0.05; plain numbers are seconds."""
    text = str(text).strip()
    for unit in sorted(UNITS, key=len, reverse=True):
        if text.endswith(unit):
            return float(text[: -len(unit)]) * UNITS[unit]
    return float(text)


def count(text):
    """'1M' -> 1000000."""
    text = str(text).strip()
    if text[-1:] in COUNTS:
        return int(float(text[:-1]) * COUNTS[text[-1]])
    return int(float(text))


def channel_list(text):
    return [int(c) for c in text.split(",")] if text else None


def label_map(text):
    """'1=GPIO0,2=EN' -> {1: 'GPIO0', 2: 'EN'}"""
    out = {}
    for part in (text or "").split(","):
        if part:
            ch, name = part.split("=", 1)
            out[int(ch)] = name.strip().replace(" ", "-").replace("_", "-")
    return out


def ms(t):
    return f"{t * 1e3:10.3f} ms"


# --- scope commands -------------------------------------------------------------


def open_scope(args):
    from .scope import Scope, ScopeBusy

    try:
        return Scope(args.resource)
    except ScopeBusy as e:
        sys.exit(str(e))


def print_settings(s):
    tb, acq, trig = s["timebase"], s["acquire"], s["trigger"]
    print(s["idn"])
    print(f"timebase {tb['scale_s']:g} s/div, centre {tb['offset_s']:+g} s, roll {'on' if tb['roll'] else 'off'}")
    print(f"acquire  {acq['mdepth']:g} pts, {acq['srate']:g} Sa/s, {acq['type']}")
    print(f"trigger  {trig['mode']} {trig['source']} {trig['slope']} {trig['level_v']:g} V, "
          f"sweep {trig['sweep']}, status {trig['status']}")
    for c, ch in s["channels"].items():
        print(f"CH{c}      {'on ' if ch['on'] else 'off'} {ch['coupling']} {ch['scale_v']:g} V/div, "
              f"offset {ch['offset_v']:+g} V, probe {ch['probe']:g}x")


def cmd_show(args):
    s = open_scope(args).settings()
    if args.json:
        print(json.dumps(s, indent=2))
    else:
        print_settings(s)


def cmd_capture(args):
    scope = open_scope(args)
    print(scope.idn())
    scope.capture(args.out, args.name, channel_list(args.channels), args.raw,
                  not args.no_png, not args.no_csv, label_map(args.labels))


def cmd_arm(args):
    scope = open_scope(args)
    for ch in channel_list(args.channels) or []:
        scope.setup_channel(ch, args.scale, args.zero, args.coupling)
    errors = scope.arm(args.source, args.level, args.slope,
                       seconds(args.timebase) if args.timebase else None,
                       seconds(args.pre) if args.pre else None,
                       count(args.mdepth) if args.mdepth else None)
    for e in errors:
        print(f"scope error: {e}")
    print_settings(scope.settings())
    if errors:
        sys.exit("Some settings were rejected; see above.")
    if not args.wait:
        print("\nArmed. When it has triggered: dho wait -n NAME (or dho capture --raw)")
        return
    print("\nArmed; waiting for the trigger (Ctrl-C to give up)...", flush=True)
    scope.wait_trigger()
    print("Triggered.", flush=True)
    scope.capture(args.out, args.name, channel_list(args.capture_channels), raw=True, labels=label_map(args.labels))


def cmd_wait(args):
    scope = open_scope(args)
    print(f"status {scope.status()}; waiting for the trigger (Ctrl-C to give up)...", flush=True)
    if not scope.wait_trigger(seconds(args.timeout) if args.timeout else None):
        sys.exit("Timed out.")
    scope.capture(args.out, args.name, channel_list(args.channels), raw=True, labels=label_map(args.labels))


def cmd_button(args):
    scope = open_scope(args)
    {"run": scope.run, "stop": scope.stop, "single": scope.single, "force": scope.force,
     "auto": scope.autoscale}[args.cmd]()
    for e in scope.errors():
        print(f"scope error: {e}")
    print(f"status {scope.status()}")


def cmd_send(args):
    scope = open_scope(args)
    for c in args.commands:
        if c.rstrip().endswith("?"):
            print(scope.query(c))
        else:
            scope.write(c)
    for e in scope.errors():
        print(f"scope error: {e}")


# --- analysis commands ------------------------------------------------------------


def load(args):
    from . import analyze

    t, cols = analyze.load(args.csv)
    print(f"{len(t)} points, {t[0]:g} to {t[-1]:g} s, {(t[1] - t[0]) * 1e6:g} us/sample", file=sys.stderr)
    return analyze, t, cols


def fmt_values(analyze, vals):
    return "  ".join(f"{analyze.short(n)} {v:6.3f}" for n, v in vals.items())


def cmd_timeline(args):
    analyze, t, cols = load(args)
    names = list(cols)
    print(f"{'t':>13}  " + "  ".join(f"{analyze.short(n) + ' mean [min, max]':>24}" for n in names))
    for a, stats in analyze.timeline(t, cols, seconds(args.step),
                                     seconds(args.start) if args.start else None,
                                     seconds(args.end) if args.end else None):
        print(f"{ms(a)}  " + "  ".join(f"{m:7.3f} [{lo:6.2f},{hi:6.2f}]" for m, lo, hi in stats.values()))


def cmd_edges(args):
    analyze, t, cols = load(args)
    name = analyze.pick(cols, args.channel)
    x = analyze.smooth(t, cols[name], seconds(args.smooth)) if args.smooth else cols[name]
    found = analyze.edges(t, x, args.level, args.hyst, args.slope)
    print(f"{analyze.short(name)} crosses {args.level} V: {len(found)} edges")
    for when, kind in found[: args.max]:
        print(f"{ms(when)}  {kind:4}  {fmt_values(analyze, analyze.values_at(t, cols, when))}")
    if len(found) > args.max:
        print(f"... {len(found) - args.max} more (--max)")


def cmd_at(args):
    analyze, t, cols = load(args)
    span = seconds(args.span) if args.span else 0
    for when in args.times:
        print(f"{ms(seconds(when))}  {fmt_values(analyze, analyze.values_at(t, cols, seconds(when), span))}")


def cmd_uart(args):
    analyze, t, cols = load(args)
    name = analyze.pick(cols, args.channel)
    m = slice(None)
    if args.start or args.end:
        import numpy as np
        lo = seconds(args.start) if args.start else -np.inf
        hi = seconds(args.end) if args.end else np.inf
        m = (t >= lo) & (t <= hi)
    data, first, errors = analyze.uart(t[m], cols[name][m], args.baud, args.threshold, invert=args.invert)
    where = f"from {first * 1e3:.3f} ms" if first is not None else "no start bits found"
    print(f"{len(data)} bytes {where}, {errors} framing errors", file=sys.stderr)
    sys.stdout.buffer.write(data) if args.binary else print(data.decode("ascii", "replace"))


# --- parser ----------------------------------------------------------------------


def main():
    ap = argparse.ArgumentParser(prog="dho", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-r", "--resource", help="VISA resource (default: first Rigol on USB), e.g. TCPIP::192.168.1.50::INSTR")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def outputs(p, default_name):
        p.add_argument("-o", "--out", type=Path, default=Path("captures"), help="output folder (default ./captures)")
        p.add_argument("-n", "--name", default=default_name, help="file name prefix")
        p.add_argument("-l", "--labels", help="channel names for the CSV header, e.g. 1=GPIO0,2=EN,3=TX")

    p = sub.add_parser("show", help="print the scope's settings")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("capture", help="save screenshot, CSV and settings JSON")
    outputs(p, "capture")
    p.add_argument("-c", "--channels", help="e.g. 1,2 (default: those displayed)")
    p.add_argument("--raw", action="store_true", help="whole acquisition memory, not the screen's 1000 points")
    p.add_argument("--no-png", action="store_true")
    p.add_argument("--no-csv", action="store_true")
    p.set_defaults(func=cmd_capture)

    p = sub.add_parser("arm", help="edge trigger, single shot")
    p.add_argument("--source", type=int, required=True, help="trigger channel")
    p.add_argument("--level", type=float, required=True, help="trigger level, V")
    p.add_argument("--slope", choices=("rise", "fall"), default="rise")
    p.add_argument("--timebase", help="per division, e.g. 50ms")
    p.add_argument("--pre", help="time shown before the trigger, e.g. 150ms")
    p.add_argument("--mdepth", help="memory depth, e.g. 1M")
    p.add_argument("--channels", help="channels to set up (DC, --scale, --zero), e.g. 1,2,3")
    p.add_argument("--scale", type=float, help="V/div for --channels")
    p.add_argument("--zero", type=float, help="divisions below centre for 0 V, for --channels")
    p.add_argument("--coupling", default="DC", choices=("DC", "AC", "GND"))
    p.add_argument("--wait", action="store_true", help="wait for the trigger, then capture --raw")
    p.add_argument("--capture-channels", help="channels to save with --wait (default: displayed)")
    outputs(p, "trigger")
    p.set_defaults(func=cmd_arm)

    p = sub.add_parser("wait", help="wait for an armed scope to trigger, then capture --raw")
    outputs(p, "trigger")
    p.add_argument("-c", "--channels", help="default: those displayed")
    p.add_argument("--timeout", help="give up after, e.g. 5m")
    p.set_defaults(func=cmd_wait)

    for name, text in (("run", "RUN"), ("stop", "STOP"), ("single", "SINGLE"), ("force", "force a trigger"),
                       ("auto", "AUTO (autoscale)")):
        sub.add_parser(name, help=text).set_defaults(func=cmd_button)

    p = sub.add_parser("send", help="raw SCPI; commands ending in ? print the reply")
    p.add_argument("commands", nargs="+")
    p.set_defaults(func=cmd_send)

    p = sub.add_parser("timeline", help="mean/min/max of every channel per time window")
    p.add_argument("csv")
    p.add_argument("--step", default="20ms")
    p.add_argument("--start", help="e.g. --start=-40ms (use = for negative times)")
    p.add_argument("--end")
    p.set_defaults(func=cmd_timeline)

    p = sub.add_parser("edges", help="where a channel crosses a level, and every channel's value there")
    p.add_argument("csv")
    p.add_argument("channel", help="column: 2, CH2 or a label such as EN")
    p.add_argument("--level", type=float, required=True)
    p.add_argument("--hyst", type=float, default=0.1, help="hysteresis band, V (default 0.1)")
    p.add_argument("--slope", choices=("rise", "fall", "both"), default="both")
    p.add_argument("--smooth", help="moving average first, e.g. 50us")
    p.add_argument("--max", type=int, default=50)
    p.set_defaults(func=cmd_edges)

    p = sub.add_parser("at", help="every channel's value at given times")
    p.add_argument("csv")
    p.add_argument("times", nargs="+", help="e.g. 522ms 0.6")
    p.add_argument("--span", help="average over this long from each time, e.g. 1ms")
    p.set_defaults(func=cmd_at)

    p = sub.add_parser("uart", help="decode a serial line from a capture")
    p.add_argument("csv")
    p.add_argument("channel", help="column: 3, CH3 or a label such as TX")
    p.add_argument("--baud", type=float, default=115200)
    p.add_argument("--threshold", type=float, help="logic threshold, V (default: midway)")
    p.add_argument("--invert", action="store_true", help="idle-low line (RS-232 levels)")
    p.add_argument("--start", help="decode from, e.g. 100ms (use = for negative times)")
    p.add_argument("--end")
    p.add_argument("--binary", action="store_true", help="write raw bytes to stdout")
    p.set_defaults(func=cmd_uart)

    args = ap.parse_args()
    try:
        args.func(args)
    except KeyboardInterrupt:
        sys.exit("Interrupted.")
    except (KeyError, ValueError) as e:
        sys.exit(str(e).strip("'\""))


if __name__ == "__main__":
    main()
