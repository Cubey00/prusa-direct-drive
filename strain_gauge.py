#strain_gauge
import math, re, socket, threading, json, time
from collections import deque
from pathlib import Path
import numpy as np

# grams = SCALE * tared_reading, edit calibration.json to change it (fit found with the GUI)
CALIB_FILE = Path(__file__).resolve().parent / "calibration.json"


def read_scale(path=CALIB_FILE):
    """(scale, problem): the load cell scale from calibration.json, problem None when it is a finite
    positive number, else (None, why). Review 2026-12-14: a missing file silently turned raw
    values into 'grams' (scale 1.0)."""
    path = Path(path)
    try:
        scale = json.loads(path.read_text())["scale"]
    except (OSError, KeyError, TypeError, ValueError) as e:
        return None, f"no valid {path.name} ({type(e).__name__}: {e})"
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(scale) or scale <= 0:
        return None, f"{path.name} has no usable scale ({scale!r}: needs a finite number > 0)"
    return float(scale), None


def scale_problem(path=CALIB_FILE):
    """Why the load cell forces are not verified grams, or None (read fresh from the file)."""
    return read_scale(path)[1]


def reload_scale(path=CALIB_FILE):
    """Read calibration.json again into SCALE (for a process that started while it was missing).
    Returns the problem or None; SCALE stays 1.0 (raw) while there is a problem."""
    global SCALE, SCALE_PROBLEM
    scale, SCALE_PROBLEM = read_scale(path)
    SCALE = 1.0 if SCALE_PROBLEM else scale
    return SCALE_PROBLEM


SCALE, SCALE_PROBLEM = 1.0, None
if reload_scale():         # still streams (jogging, the force guard), but force runs refuse to start
    print(f"{SCALE_PROBLEM}: load cell values are raw, not grams")

_RE = re.compile(r'\bloadcell r=(-?\d+)i,o=(-?\d+)i,s=(-?\d+(?:\.\d+)?(?:e-?\d+)?)')
_POS_RE = re.compile(r'\bpos_([xyz]) v=(-?\d+(?:\.\d+)?)')

# telemetry() states: no valid sample ever, the last one too old, or recent enough
MISSING, STALE, FRESH = "missing", "stale", "fresh"


POS_MAX_AGE = 1.0     # s: a streamed position older than this is not trusted (live_pos)


#ADJUST HISTORY TO CHANGE HOW LONG STRAIN GAUGE DATA WILL BE DISPLAYED
class StrainGauge:
    TARE_SAMPLES = 300

    def __init__(self, port=8514, history=900, debug=False):
        self.pos = {"x": None, "y": None, "z": None}
        self.pos_time = {"x": None, "y": None, "z": None}    # time.monotonic() of the last update
        self.port, self.debug = port, debug
        self.samples = deque(maxlen=history)   # absolute values, appended by the UDP thread
        self.timed = deque(maxlen=history)     # (sample number, perf_counter at arrival, absolute value)
        self.offset = 0.0                      # tare
        self._count = 0                        # samples received in total
        self._seen = 0                         # _count at the last drain()
        self.last_sample_at = None             # time.monotonic() when the last valid sample arrived
        self.last_sample_pc = None             # time.perf_counter() of the same (pathprogrammer.acquisition clock)
        self.invalid = 0                       # loadcell lines whose value was not a finite number
        self._stop = threading.Event()
        self._thread = None

    def live_pos(self, axis, max_age=POS_MAX_AGE):
        """The streamed position of `axis`, or None when it has not been updated for max_age s.
        After a print the printer once sent pos_z only a few times and then stopped, while the
        load cell kept coming: the stale Z (224.39, from just after the print) was taken as the
        contact height of a cone at Z 52.2, and the retouch went to the bottom of the travel."""
        t = self.pos_time.get(axis)
        if t is None or time.monotonic() - t > max_age:
            return None
        return self.pos[axis]

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def can_tare(self):
        return len(self.samples) >= self.TARE_SAMPLES

    def tare(self):
        """Returns True if the tare was applied, False if not enough samples yet."""
        if not self.can_tare():
            return False
        recent = self.recent(self.TARE_SAMPLES)
        self.offset = sum(recent) / len(recent)
        return True

    def tare_fresh(self, n=None, timeout=5.0):
        """Tare on n samples that all arrive after this call (e.g. once a move has finished),
        so nothing from before is averaged in. Returns False if they don't arrive in time."""
        n = n or self.TARE_SAMPLES
        if not self.wait_samples(n, timeout):
            return False
        recent = self.recent(n)
        self.offset = sum(recent) / len(recent)
        return True

    def wait_samples(self, n, timeout=5.0):
        """Block until n samples have arrived after this call. False on timeout."""
        start = self._count
        deadline = time.monotonic() + timeout
        while self._count - start < n:
            if time.monotonic() > deadline:
                return False
            time.sleep(0.002)
        return True

    def tare_to(self, value):
        self.offset = value

    def recent(self, n):
        """Thread-safe copy of the last n absolute samples (the UDP thread appends to the deque)."""
        for _ in range(5):
            try:
                return list(self.samples)[-n:]
            except RuntimeError:        # deque mutated during iteration
                continue
        return []

    def since(self, number):
        """(number, perf_counter time, absolute value) of every kept sample after sample `number`
        (0 = all kept ones); thread-safe copy like recent()."""
        for _ in range(5):
            try:
                return [s for s in list(self.timed) if s[0] > number]
            except RuntimeError:        # deque mutated during iteration
                continue
        return []

    def drain(self):
        """True if new samples arrived since the last call."""
        new = self._count != self._seen
        self._seen = self._count
        return new

    @staticmethod
    def grams(value):
        """Convert a tared reading (or list of them) to grams."""
        if isinstance(value, (list, tuple)):
            return [SCALE * v for v in value]
        return SCALE * value

    def age_s(self):
        """Seconds since the last valid load cell sample arrived; None if none ever did."""
        t = self.last_sample_at
        return None if t is None else max(0.0, time.monotonic() - t)

    def telemetry(self, max_age_s):
        """MISSING (no valid sample yet), STALE (the last one is older than max_age_s) or FRESH.
        force_g() keeps averaging its buffer when the UDP stream stops, so anything that moves
        on the force must check this first."""
        age = self.age_s()
        if age is None:
            return MISSING
        return STALE if age > max_age_s else FRESH

    def telemetry_problem(self, max_age_s):
        """None while the data is fresh, else why not (English, for the user)."""
        state = self.telemetry(max_age_s)
        if state == MISSING:
            return "No load cell data received (UDP metrics from the printer)."
        if state == STALE:
            return (f"Load cell data lost: the last sample is {self.age_s():.2f} s old "
                    f"(limit {max_age_s:g} s). The UDP metrics stream from the printer stopped.")
        return None

    def force_g(self, n=300):
        """Tared force in grams, averaged over the last n samples. None if no data yet.
        Does NOT check freshness: see telemetry() / age_s()."""
        s = self.recent(n)
        if not s:
            return None
        return self.grams(sum(s) / len(s) - self.offset)

    def view_smoothed(self, window=32):
        """Tared samples, smoothed with a trailing moving average."""
        vals = np.array(self.recent(len(self.samples)))
        if not len(vals):
            return []
        window = max(1, int(window))
        sums = np.cumsum(vals)
        sums[window:] -= sums[:-window].copy()
        counts = np.minimum(np.arange(1, len(vals) + 1), window)
        return (sums / counts - self.offset).tolist()

    def _worker(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", self.port))
            sock.settimeout(0.5)
            while not self._stop.is_set():
                try:
                    data, _ = sock.recvfrom(4096)
                except socket.timeout:
                    continue
                text = data.decode(errors="replace")
                if self.debug:
                    print("RAW:", text)
                for line in text.splitlines():
                    self._parse(line)

    def _parse(self, line):
        if m := _RE.search(line):
            # raw reading only: the firmware's own offset (o=) is re-zeroed whenever the printer
            # homes or calibrates with the load cell, which would shift our tare by that jump and
            # trip the force guard. Our tare removes the constant part anyway, so the
            # calibration.json scale (fitted on tared readings) still holds.
            raw, scale = int(m.group(1)), float(m.group(3))
            value = raw * scale
            if not math.isfinite(value):
                self.invalid += 1           # not a valid sample: it does not make the data fresh
                return
            self.samples.append(value)
            self._count += 1
            self.last_sample_at = time.monotonic()
            self.last_sample_pc = time.perf_counter()   # same moment, acquisition clock (photo labels)
            self.timed.append((self._count, self.last_sample_pc, value))
        elif pm := _POS_RE.search(line):
            self.pos[pm.group(1)] = float(pm.group(2))
            self.pos_time[pm.group(1)] = time.monotonic()
