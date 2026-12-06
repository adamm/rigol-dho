# rigol-dho

Capture, set up and analyze a Rigol DHO800/DHO900 oscilloscope from the command line or Python.
Tested on a DHO804 (firmware 00.01.04) over USB on macOS.

```bash
uv tool install --editable ~/git/rigol-dho    # installs the `dho` command
brew install libusb                           # USB access (pyusb)
```

Only one program can hold the scope's USB connection: quit EEZ Studio or Rigol's software first.
For LAN, pass `-r TCPIP::<ip>::INSTR` to any scope command.

## Claude Code skill

[`skill/rigol-scope`](skill/rigol-scope/SKILL.md) is a [Claude Code](https://claude.com/claude-code)
skill that drives the scope through `dho`. It covers:

- **Wiring checks:** asking where each probe is clipped, then checking that against the data.
- **The single-shot workflow:** arm, have you power-cycle the board, capture, and check the
  capture contains the event.
- **Trigger choice:** setting the level above contact bounce, and picking the timebase and
  pre-trigger time from RC delays.
- **Analysis:** going from `timeline` to `edges` to `at`, and reading a serial log off a probed TX pin.
- **Lessons from past debugging:** measuring at the instant a pin is sampled, and spotting a board
  that's back-powered while "off".

It also includes [`decode_uart.py`](skill/rigol-scope/decode_uart.py), a standalone UART decoder
for any capture CSV, which runs with `uv run` even where the package isn't installed.

To add the skill, link it into your personal skills folder so it stays in step with this repo:

```bash
mkdir -p ~/.claude/skills
ln -sfn ~/git/rigol-dho/skill/rigol-scope ~/.claude/skills/rigol-scope
```

Start a new Claude Code session; `rigol-scope` then appears in its skill list, and Claude uses it
when you ask for scope measurements or captures. To add it to a single project instead, link it
into that project's `.claude/skills/` folder. Install `dho` (above) first, since the skill calls it.

## Capturing

```bash
dho show                                       # current settings
dho capture -n idle -l 1=GPIO0,2=EN,3=TX       # screenshot + 1000-point CSV + settings JSON
dho capture -n idle --raw                      # whole acquisition memory (stops the scope while reading)
```

Files go to `./captures/<name>-<time>.{png,csv,json}`. The CSV has `time_s` and one column per
channel, named `CH2_V`, or `CH2_EN_V` with a label. The JSON holds the scope's settings at capture time.

### Single-shot triggers

```bash
# EN on CH2: trigger as it rises through 1.5 V, 50 ms/div, 150 ms shown before the trigger
dho arm --source 2 --level 1.5 --timebase 50ms --pre 150ms \
        --channels 1,2,3 --scale 1 --zero 3 --wait -n poweron -l 1=GPIO0,2=EN,3=TX
```

`--wait` blocks until the trigger, then saves a raw capture. Without it, arm now and run
`dho wait -n poweron` (or `dho capture --raw`) later; the scope keeps a single-shot capture until
it's re-armed. `arm` turns off the scope's automatic ROLL mode, which can't single-trigger, and
reports any setting the scope rejected.

`dho run`, `stop`, `single`, `force` and `auto` press the buttons. `dho send` passes raw SCPI;
commands ending in `?` print their reply.

## Analyzing a capture

No scope needed:

```bash
dho timeline captures/poweron-*.csv --step 20ms               # mean [min, max] per window
dho edges captures/poweron-*.csv EN --level 1.5 --smooth 50us  # crossings + all channels there
dho at captures/poweron-*.csv 120ms 121ms                      # all channels at given times
dho uart captures/poweron-*.csv TX --baud 115200               # decode a probed TX line
```

`dho uart` reads a serial log straight from a scope channel, which avoids connecting a USB-serial
adapter that might back-power the board. It needs about 10 samples per bit: at 115200 baud, a
capture at 1.25 MSa/s or faster.

## Python

```python
from rigol_dho import Scope
from rigol_dho import analyze

scope = Scope()                       # first Rigol on USB; resets the USB link
scope.arm(source=2, level=1.5, timebase=0.05, pre=0.15)
scope.wait_trigger()
stem = scope.capture("captures", "poweron", raw=True, labels={2: "EN"})

t, cols = analyze.load(stem.with_suffix(".csv"))
print(analyze.edges(t, cols[analyze.pick(cols, "EN")], level=1.5))
```

## Scope quirks handled

- **Stale replies.** A reply left in the scope's output queue (EEZ Studio, or a run killed
  mid-read) misaligns every later reply and makes the scope show "Remote CMD Error". `Scope()`
  resets the USB device to clear it, then waits for the "USBTMC connected" notice to leave the
  screen before a screenshot.
- **Auto ROLL.** At slow timebases the scope switches to ROLL mode, which can't single-trigger.
  `:TIMebase:ROLL` takes `0`/`1` and rejects `OFF`.
- **Preamble point count.** It follows the last `:WAVeform:STARt`/`STOP` window, so the read
  window is set explicitly before each channel.
- **Silent rejections.** Bad settings only show up in `:SYSTem:ERRor?`, which `arm`, `send` and
  the buttons read back.
- **Homebrew libusb.** pyusb doesn't search `/opt/homebrew/lib`; the package points it there.
