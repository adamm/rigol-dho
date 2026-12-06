---
name: rigol-scope
description: Drive the user's Rigol DHO804 oscilloscope (USB) and analyze its captures to debug electronics. Use when the user wants scope measurements, screenshots or waveforms, a triggered capture (power-on, reset, a glitch, a bus), timing between signals, or a serial (UART) log read off a probed pin; also to analyze capture CSVs the `dho` tool saved earlier.
---

# Rigol DHO804 oscilloscope

The `dho` command (repo `~/git/rigol-dho`, installed with `uv tool install --editable`) talks to
the scope and analyzes its captures. `dho --help` and `dho <command> --help` list every option.
If `dho` isn't on PATH, use `uv run --project ~/git/rigol-dho dho ...`.

## Before measuring

- **Only one program can hold the scope's USB connection.** If `dho` says the scope is held by
  another program, ask the user to quit EEZ Studio or Rigol's software. Don't kill it yourself.
- **Every `dho` scope command resets the USB link first.** That clears stale replies, which
  otherwise misalign everything and make the scope flash "Remote CMD Error". It is harmless, and
  the scope shows "USBTMC connected" for a few seconds.
- **Ask where each probe is clipped and record it with `-l 1=GPIO0,2=EN,3=TX`.** Labels end up in
  the CSV header and the settings JSON, so later analysis can refer to signals by name.
- **Then check the wiring against the data rather than trusting it.** A channel that should be a
  supply rail but rises after a node that is pulled up to that rail is not on the rail. Say so
  before drawing conclusions from it.

## Capturing

```bash
dho show                                   # current settings
dho capture -n NAME -l ...                 # screenshot + 1000-point CSV + settings JSON in ./captures
dho capture -n NAME --raw                  # whole memory (1M points by default)
dho arm --source 2 --level 1.5 --timebase 50ms --pre 150ms --channels 1,2,3 --scale 1 --zero 3
dho wait -n NAME -l ...                    # once it has triggered: save a raw capture
dho run | stop | single | force | auto
dho send ':CHAN1:SCAL 0.5' ':CHAN1:SCAL?'   # raw SCPI; read back with the ? form
```

Run `dho` from the project the measurements are for, so `./captures` lands there. Keep
captures out of git unless the user wants them; a raw CSV is about 45 MB.

### Single-shot workflow (power-on, reset, an event the user causes)

1. Arm, then tell the user exactly what to do: "power the board off, then on".
2. Either run `dho arm ... --wait -n NAME` in the background (it saves when it triggers, and you
   are notified), or arm without `--wait` and run `dho wait -n NAME` after the user says it's done.
   The scope holds a triggered capture until it's re-armed, so a killed `--wait` loses nothing.
3. **Check that the capture contains the event before analyzing it.** Run `dho timeline` first.
   Plugging in power makes contact bounce: microsecond spikes reaching most of the rail, tens to
   hundreds of milliseconds before power is really on. A trigger on a fast rail catches the
   bounce instead.
   - Trigger on a slow, filtered signal above the bounce. An RC-delayed EN at 2.5 V works where
     1.5 V doesn't.
   - Or trigger on a node that is quiet until real power arrives.
   - Widen `--pre` so the window still covers the event.
4. **Pick the timebase and `--pre` from the circuit.** With an RC delay, τ = R × C, and the
   signal reaches level V of a supply Vs after −τ·ln(1 − V/Vs). Make sure the window covers both
   the cause and the effect.

`arm` turns off automatic ROLL mode, which takes over at slow timebases and can't single-trigger.
It also reports any setting the scope rejected.

## Analyzing a capture

No scope needed. Use these rather than reading the CSV, which is a million rows:

```bash
dho timeline FILE.csv --step 20ms [--start=-40ms --end 500ms]   # mean [min,max] per window
dho edges FILE.csv EN --level 1.5 [--slope rise] [--smooth 50us]  # crossings, all channels there
dho at FILE.csv 120ms 120.5ms [--span 1ms]                        # all channels at given times
dho uart FILE.csv TX --baud 115200 [--start 100ms]                # decode a serial line
```

Write negative times with `=`, as in `--start=-40ms`. Look at the PNG with Read to see the
scope's own view. `FILE.json` has the settings the capture was taken with.

Work from coarse to fine: `timeline` to find the events, then `edges` or a finer `timeline`
around them, then `at` for values at the instants that matter. Report times relative to a
named event, such as "EN crossed 1.74 V 119.8 ms after power-up", not relative to the trigger.

### Reading a serial log off a pin

Probe the device's TX pin and `dho uart` the column. That gives the boot log without connecting
a USB-serial adapter, whose TX line can back-power a board that is off. It needs about 10
samples per bit; 4 is the floor. For 115200 baud, capture at 1.25 MSa/s or faster: shorten the
timebase or raise `--mdepth`. `decode_uart.py` beside this file does the same job on any CSV
with a `time_s` column, if the package isn't installed:
`uv run ~/.claude/skills/rigol-scope/decode_uart.py FILE.csv 3`.

## Lessons from debugging

- **Steady-state readings can mislead.** Boot strapping pins and resets are sampled at an
  instant, such as the moment EN releases reset. Measure every channel at that instant with
  `dho at`, not only the settled value.
- **Check the pre-trigger "off" levels.** Nonzero rails or pins on a board that is off mean
  something is back-powering it, often a debug adapter's TX idling high through the chip's
  protection diodes. That can also stop the power-on reset from happening.
- **Pull-up arithmetic.** With an external pull-up R to Vs and a node voltage V, the load is
  R_leak = R × V / (Vs − V). An ESP32's internal pull-up is roughly 45 kΩ, and its input-high
  threshold is about 0.75 × VDD.
- **Change one thing at a time between captures.** Note which bodge wires and adapters were
  connected for each capture, and give each capture a descriptive `-n` name.
- **Power and heat.** Ask before anything that would raise current through the board under test.
