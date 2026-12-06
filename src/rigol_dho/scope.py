"""Connection and control for Rigol DHO800/DHO900 oscilloscopes.

Tested on a DHO804, firmware 00.01.04, over USB on macOS. Quirks this handles:

- Another program (EEZ Studio, or a run that was killed mid-read) can leave a reply
  in the scope's output queue. Every later reply is then misaligned, and the scope
  flashes "Remote CMD Error". Resetting the USB device on connect clears it.
- Only one program can hold the USB interface. Quit EEZ Studio or UltraScope first.
- At slow timebases the scope switches to ROLL mode by itself, which can't
  single-trigger. `:TIMebase:ROLL` takes 0/1; it rejects OFF.
- The point count in `:WAVeform:PREamble?` follows the last `:WAVeform:STARt`/`STOP`
  window, so set the window before reading each channel.
- Rejected settings fail silently unless you read `:SYSTem:ERRor?`.
"""

import datetime as dt
import json
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore", message=".*(psutil|zeroconf).*")  # LAN discovery we don't use

RIGOL_USB_VENDOR = 0x1AB1
SCREEN_POINTS = 1000  # points :WAVeform:MODE NORMal returns
RAW_CHUNK = 100_000  # points per :WAVeform:DATA? read in RAW mode
DIVS_X = 10  # horizontal divisions on screen
RESET_SETTLE_S = 1.0
NOTICE_CLEAR_S = 4.0  # the "USBTMC connected" notice, which would show in screenshots


def _load_libusb():
    """Point pyusb at Homebrew's libusb, which isn't in the default search path.

    pyusb caches the first backend it loads, so later calls (from pyvisa-py) reuse it.
    """
    import usb.backend.libusb1 as libusb1

    for lib in ("/opt/homebrew/lib/libusb-1.0.dylib", "/usr/local/lib/libusb-1.0.dylib"):
        if Path(lib).exists():
            libusb1.get_backend(find_library=lambda _name, lib=lib: lib)
            return


class ScopeBusy(RuntimeError):
    pass


def _busy(e):
    return "Access denied" in str(e) or "Resource busy" in str(e)


BUSY_HINT = "is held by another program. Quit EEZ Studio or Rigol's software (or another dho run) and retry."


class Scope:
    def __init__(self, resource=None, reset=True, timeout_s=20):
        import pyvisa

        _load_libusb()
        rm = pyvisa.ResourceManager("@py")
        self.resource = resource or self.find(rm)
        self._reset_at = None
        if reset and self.resource.upper().startswith("USB"):
            try:
                self._reset_usb()
            except Exception as e:
                if _busy(e):
                    raise ScopeBusy(f"{self.resource} {BUSY_HINT}") from e
                raise
        try:
            self.inst = rm.open_resource(self.resource)
        except Exception as e:
            if _busy(e):
                raise ScopeBusy(f"{self.resource} {BUSY_HINT}") from e
            raise
        self.inst.timeout = timeout_s * 1000
        self.inst.chunk_size = 1 << 20
        self.write("*CLS")

    @staticmethod
    def find(rm):
        for r in rm.list_resources("USB?*INSTR"):
            if int(r.split("::")[1], 0) == RIGOL_USB_VENDOR:
                return r
        raise RuntimeError("No Rigol scope found on USB. Is it connected and switched on? "
                           "For LAN, pass a resource such as TCPIP::192.168.1.50::INSTR.")

    def _reset_usb(self):
        import usb.core

        _, vendor, product, serial = self.resource.split("::")[:4]
        for dev in usb.core.find(find_all=True, idVendor=int(vendor, 0), idProduct=int(product, 0)):
            if dev.serial_number == serial:
                dev.reset()
                self._reset_at = time.monotonic()
                time.sleep(RESET_SETTLE_S)

    # --- SCPI ---------------------------------------------------------------

    def write(self, cmd):
        self.inst.write(cmd)

    def query(self, cmd):
        return self.inst.query(cmd).strip()

    def errors(self):
        """Drain and return the scope's error queue."""
        out = []
        while True:
            err = self.query(":SYSTem:ERRor?")
            if err.startswith("0,") or err.startswith("+0,"):
                return out
            out.append(err)

    def idn(self):
        return self.query("*IDN?")

    # --- buttons ------------------------------------------------------------

    def run(self):
        self.write(":RUN")

    def stop(self):
        self.write(":STOP")

    def single(self):
        self.write(":SINGle")

    def force(self):
        self.write(":TFORce")

    def autoscale(self):
        self.write(":AUToscale")

    def status(self):
        """RUN, WAIT, TD, AUTO or STOP."""
        return self.query(":TRIGger:STATus?")

    def wait_trigger(self, timeout_s=None, poll_s=0.5):
        """Block until a single-shot acquisition has completed (status STOP)."""
        start = time.monotonic()
        while self.status() != "STOP":
            if timeout_s is not None and time.monotonic() - start > timeout_s:
                return False
            time.sleep(poll_s)
        return True

    # --- settings -----------------------------------------------------------

    def settings(self):
        f = lambda q: float(self.query(q))
        s = {
            "idn": self.idn(),
            "timebase": {"scale_s": f(":TIMebase:MAIN:SCALe?"), "offset_s": f(":TIMebase:MAIN:OFFSet?"),
                         "roll": self.query(":TIMebase:ROLL?") in ("1", "ON")},
            "acquire": {"mdepth": f(":ACQuire:MDEPth?"), "srate": f(":ACQuire:SRATe?"),
                        "type": self.query(":ACQuire:TYPE?")},
            "trigger": {"mode": self.query(":TRIGger:MODE?"), "sweep": self.query(":TRIGger:SWEep?"),
                        "status": self.status(), "source": self.query(":TRIGger:EDGE:SOURce?"),
                        "slope": self.query(":TRIGger:EDGE:SLOPe?"), "level_v": f(":TRIGger:EDGE:LEVel?")},
            "channels": {},
        }
        for c in range(1, 5):
            s["channels"][c] = {
                "on": self.query(f":CHANnel{c}:DISPlay?") in ("1", "ON"),
                "coupling": self.query(f":CHANnel{c}:COUPling?"),
                "scale_v": f(f":CHANnel{c}:SCALe?"),
                "offset_v": f(f":CHANnel{c}:OFFSet?"),
                "probe": f(f":CHANnel{c}:PROBe?"),
            }
        return s

    def displayed_channels(self):
        return [c for c in range(1, 5) if self.query(f":CHANnel{c}:DISPlay?") in ("1", "ON")]

    def setup_channel(self, ch, scale=None, zero_div=None, coupling="DC", on=True):
        """zero_div puts 0 V that many divisions below the centre (negative: above)."""
        self.write(f":CHANnel{ch}:DISPlay {'ON' if on else 'OFF'}")
        if coupling:
            self.write(f":CHANnel{ch}:COUPling {coupling}")
        if scale is not None:
            self.write(f":CHANnel{ch}:SCALe {scale}")
        if zero_div is not None:
            actual = float(self.query(f":CHANnel{ch}:SCALe?"))
            self.write(f":CHANnel{ch}:OFFSet {-zero_div * actual}")

    def arm(self, source, level, slope="rise", timebase=None, pre=None, mdepth=None):
        """Edge trigger, single shot. pre = seconds of screen shown before the trigger.

        Returns the scope's error queue; an empty list means every setting took.
        """
        self.write(":TIMebase:ROLL 0")
        self.write(":TIMebase:MODE MAIN")
        self.write(":TIMebase:DELay:ENABle 0")
        if timebase is not None:
            self.write(f":TIMebase:MAIN:SCALe {timebase}")
        if pre is not None:
            scale = float(self.query(":TIMebase:MAIN:SCALe?"))
            # OFFSet is the time at the screen's centre, relative to the trigger.
            self.write(f":TIMebase:MAIN:OFFSet {DIVS_X / 2 * scale - pre}")
        if mdepth is not None:
            self.write(f":ACQuire:MDEPth {int(mdepth)}")
        self.write(":TRIGger:MODE EDGE")
        self.write(":TRIGger:COUPling DC")
        self.write(f":TRIGger:EDGE:SOURce CHANnel{source}")
        self.write(f":TRIGger:EDGE:SLOPe {'POSitive' if slope == 'rise' else 'NEGative'}")
        self.write(f":TRIGger:EDGE:LEVel {level}")
        self.single()
        time.sleep(0.5)
        return self.errors()

    # --- data ---------------------------------------------------------------

    def screenshot(self, path):
        if self._reset_at is not None:
            remaining = self._reset_at + NOTICE_CLEAR_S - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
        png = self.inst.query_binary_values(":DISPlay:DATA? PNG", datatype="B", container=bytes)
        Path(path).write_bytes(png)

    def read_channel(self, ch, raw=False):
        """Return (times_s, volts) numpy arrays. raw=True reads all of memory; stop the scope first."""
        import numpy as np

        self.write(f":WAVeform:SOURce CHANnel{ch}")
        self.write(f":WAVeform:MODE {'RAW' if raw else 'NORMal'}")
        self.write(":WAVeform:FORMat WORD")
        points = int(float(self.query(":ACQuire:MDEPth?"))) if raw else SCREEN_POINTS
        self.write(":WAVeform:STARt 1")
        self.write(f":WAVeform:STOP {points}")

        pre = [float(v) for v in self.query(":WAVeform:PREamble?").split(",")]
        xinc, xorig, xref, yinc, yorig, yref = pre[4:10]

        chunk = RAW_CHUNK if raw else points
        data = []
        for start in range(1, points + 1, chunk):
            self.write(f":WAVeform:STARt {start}")
            self.write(f":WAVeform:STOP {min(start + chunk - 1, points)}")
            data.append(self.inst.query_binary_values(":WAVeform:DATA?", datatype="H", container=np.array))
        codes = np.concatenate(data).astype(np.float64)
        volts = (codes - yorig - yref) * yinc
        times = (np.arange(len(codes)) - xref) * xinc + xorig
        return times, volts

    def capture(self, out, name="capture", channels=None, raw=False, png=True, csv=True, labels=None, log=print):
        """Save <out>/<name>-<time>.png, .csv and .json (settings). Returns the file stem.

        channels=None reads those displayed. labels maps channel -> name for the CSV header.
        raw=True stops a running scope while reading and restarts it afterwards.
        """
        import numpy as np

        labels = labels or {}
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        stem = out / f"{name}-{dt.datetime.now():%Y%m%d-%H%M%S}"

        settings = self.settings()
        settings["labels"] = {str(k): v for k, v in labels.items()}
        if png:
            self.screenshot(stem.with_suffix(".png"))
            log(f"wrote {stem.with_suffix('.png')}")
        if csv:
            channels = channels or self.displayed_channels()
            if not channels:
                raise RuntimeError("No channels displayed; pass channels.")
            resume = raw and self.status() != "STOP"
            if resume:
                self.stop()
            try:
                columns, times = [], None
                for ch in channels:
                    t, v = self.read_channel(ch, raw)
                    times = t if times is None else times
                    n = min(len(times), len(v))
                    times, columns = times[:n], [c[:n] for c in columns] + [v[:n]]
                    log(f"CH{ch}{' ' + labels[ch] if ch in labels else ''}: {len(v)} points, "
                        f"min {v.min():.4g} V, max {v.max():.4g} V, mean {v.mean():.4g} V")
            finally:
                if resume:
                    self.run()
            header = "time_s," + ",".join(f"CH{c}_{labels[c]}_V" if c in labels else f"CH{c}_V" for c in channels)
            np.savetxt(stem.with_suffix(".csv"), np.column_stack([times] + columns),
                       delimiter=",", header=header, comments="", fmt="%.9g")
            settings["capture"] = {"channels": channels, "raw": raw, "points": len(times),
                                   "t_first_s": float(times[0]), "t_last_s": float(times[-1])}
            log(f"wrote {stem.with_suffix('.csv')} ({len(times)} rows, {times[0]:.6g} to {times[-1]:.6g} s)")
        stem.with_suffix(".json").write_text(json.dumps(settings, indent=2) + "\n")
        return stem
