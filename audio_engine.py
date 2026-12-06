"""DualAudio audio engine.

Captures system audio with WASAPI loopback (via the `soundcard` library) from
one SOURCE output device and plays it on any number of TARGET output devices
at the same time.

Design
------
* One capture thread reads 10 ms blocks (48 kHz, stereo, float32) from the
  loopback of the source device and writes each block into a per-target FIFO.
* Each target has its own playback thread that reads 10 ms blocks from its
  FIFO and hands them to the device.  `player.play()` blocks until the device
  buffer has room, so every target is paced by its own hardware clock.
* Delay: the FIFO is pre-filled with silence, so the steady-state FIFO level
  *is* the delay (plus a safety buffer shared by all targets).  Changing the
  delay while running inserts silence/replays (longer) or drops audio with a
  short crossfade (shorter).
* Drift correction: each target's playback speed is nudged by at most 0.2 %
  through a windowed-sinc resampler so its averaged FIFO level stays on
  target; no audio is cut or repeated.  An empty FIFO never blocks the
  device: silence is played instead.
* Robustness: if a device disappears (Bluetooth off / out of range) the
  thread reports "Disconnected", retries every few seconds and resumes on its
  own when the device comes back.

The `backend` argument exists so the engine can be tested without real audio
hardware; by default it is the `soundcard` module.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
import warnings
from dataclasses import dataclass

import numpy as np

log = logging.getLogger("dualaudio.engine")

# ---------------------------------------------------------------- constants
SAMPLE_RATE = 48_000
CHANNELS = 2
BLOCK_FRAMES = 480                       # 10 ms
FRAMES_PER_MS = SAMPLE_RATE // 1000      # 48

MAX_DELAY_MS = 1000
PLAYER_BUFFER_FRAMES = 2880              # 60 ms WASAPI render buffer
RECORDER_BUFFER_FRAMES = 9600            # 200 ms WASAPI capture buffer
# Safety buffer: audio kept in every target's FIFO on top of its delay, so
# irregular capture (virtual cables deliver audio in bursts) never runs a
# target dry.  It is the same for all targets, so it does not affect sync.
DEFAULT_BUFFER_MS = 60
MIN_BUFFER_MS = 20
MAX_BUFFER_MS = 300
AUTO_BUFFER_STEP_MS = 20                 # auto mode: raise by this per dropout…
AUTO_BUFFER_COOLDOWN_S = 1.5             # …at most this often
SILENCE_DETECT_S = 0.2                   # see _relax_silence_detection()
READ_TIMEOUT_S = 0.02                    # wait this long for data, then play silence
DRY_MARGIN_S = 0.008                     # …or until the device has only this much left
SIGNAL_THRESHOLD = 1e-4                  # peak above this = audio is playing
HARD_TOLERANCE_FRAMES = 250 * FRAMES_PER_MS  # 250 ms excess: cut at once
# Drift correction by resampling: each target's playback speed is nudged by
# at most MAX_RATIO_DEVIATION (0.2 % = 3.5 cents, inaudible) so its FIFO level
# converges on the target level.  Nothing is skipped or repeated.
LEVEL_SMOOTHING_S = 2.0                  # FIFO level is averaged over ~2 s
CORRECTION_TIME_S = 5.0                  # a level error is corrected over ~5 s
MAX_RATIO_DEVIATION = 0.002
# Big offsets (only after a real dropout or a stall) are removed at once with a
# crossfade instead of waiting tens of seconds for the speed correction.
BIG_ERROR_FRAMES = 15 * 48               # 15 ms
BIG_STEP_MAX_FRAMES = 50 * 48
BIG_HOLDOFF_READS = 200                  # at most once every ~2 s
WARMUP_READS = 20                        # skip the first 0.2 s after (re)opening
CROSSFADE_FRAMES = 64                    # ~1.3 ms crossfade on drops
MAX_REPEAT_FRAMES = 50 * FRAMES_PER_MS   # longer delay increases insert silence
FIFO_CAPACITY_FRAMES = SAMPLE_RATE * 3   # 3 s
RETRY_SECONDS = 3.0

VB_CABLE_URL = "https://vb-audio.com/Cable/"
VB_CABLE_NAME = "CABLE Input"


def suppress_soundcard_warnings() -> None:
    """Hide soundcard's harmless 'data discontinuity in recording' warnings.

    soundcard installs an 'always' filter on import, so this must run *after*
    soundcard has been imported (a later filter takes precedence)."""
    warnings.filterwarnings("ignore", message=".*data discontinuity.*")
    try:  # pragma: no cover - only meaningful on Windows
        import soundcard  # noqa: F401
        cls = getattr(soundcard, "SoundcardRuntimeWarning", None)
        if cls is None:
            from soundcard import mediafoundation  # type: ignore
            cls = getattr(mediafoundation, "SoundcardRuntimeWarning", None)
        if cls is not None:
            warnings.filterwarnings("ignore", category=cls)
    except Exception:
        pass


def _com_init_thread() -> bool:
    """Join the multithreaded COM apartment in a worker thread (Windows).

    soundcard initialises COM on the thread that imports it.  Worker threads
    normally join the MTA implicitly, but initialising explicitly is harmless
    and protects against a GUI toolkit having put the main thread in an STA.
    Returns True if COM was initialised (and must be uninitialised later)."""
    try:
        import ctypes
        hr = ctypes.windll.ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
        return (hr & 0xFFFFFFFF) < 0x80000000             # S_OK / S_FALSE
    except Exception:
        return False


def _boost_audio_thread() -> None:
    """Register the calling thread with MMCSS ("Pro Audio") so Windows gives it
    real-time scheduling priority; fall back to a high thread priority."""
    try:
        import ctypes
        from ctypes import wintypes
        avrt = ctypes.WinDLL("avrt")
        avrt.AvSetMmThreadCharacteristicsW.restype = wintypes.HANDLE
        task = wintypes.DWORD(0)
        if avrt.AvSetMmThreadCharacteristicsW("Pro Audio", ctypes.byref(task)):
            return
    except Exception:
        pass
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.SetThreadPriority(k32.GetCurrentThread(), 2)  # THREAD_PRIORITY_HIGHEST
    except Exception:
        pass


def _relax_silence_detection(recorder) -> None:
    """soundcard returns zeros if the loopback delivers nothing for 4 device
    periods (~40 ms), assuming nothing is playing.  Virtual cables can be late
    by more than that while audio IS playing; the zeros then get inserted *in
    addition* to the late audio, which sounds like breaks.  Only treat gaps
    longer than SILENCE_DETECT_S as silence."""
    cls = type(recorder)
    prop = getattr(cls, "deviceperiod", None)
    if not isinstance(prop, property) or getattr(cls, "_dualaudio_relaxed", False):
        return

    class _Relaxed(cls):  # type: ignore[misc, valid-type]
        _dualaudio_relaxed = True

        @property
        def deviceperiod(self):
            default, minimum = prop.fget(self)
            return max(default, SILENCE_DETECT_S / 4), minimum

    try:
        recorder.__class__ = _Relaxed
    except TypeError:
        pass


def _com_uninit_thread(initialised: bool) -> None:
    if not initialised:
        return
    try:
        import ctypes
        ctypes.windll.ole32.CoUninitialize()
    except Exception:
        pass


def _as_stereo(data: np.ndarray) -> np.ndarray:
    data = np.asarray(data, dtype=np.float32)
    if data.ndim == 1:
        data = data[:, None]
    if data.shape[1] == CHANNELS:
        return data
    if data.shape[1] == 1:
        return np.repeat(data, CHANNELS, axis=1)
    return np.ascontiguousarray(data[:, :CHANNELS])


# ---------------------------------------------------------------- FIFO
class FrameFifo:
    """Thread-safe ring buffer of stereo float32 frames."""

    def __init__(self, capacity: int = FIFO_CAPACITY_FRAMES):
        self._cap = capacity
        self._buf = np.zeros((capacity, CHANNELS), dtype=np.float32)
        self._r = 0
        self._n = 0
        self._cv = threading.Condition()
        self.overflows = 0

    def __len__(self) -> int:
        return self._n

    # -- internal helpers (caller holds the lock)
    def _copy_in(self, pos: int, data: np.ndarray) -> None:
        n = len(data)
        first = min(n, self._cap - pos)
        self._buf[pos:pos + first] = data[:first]
        if first < n:
            self._buf[:n - first] = data[first:]

    def _copy_out(self, pos: int, n: int) -> np.ndarray:
        first = min(n, self._cap - pos)
        if first == n:
            return self._buf[pos:pos + n].copy()
        return np.concatenate((self._buf[pos:], self._buf[:n - first]))

    def _drop_locked(self, n: int, crossfade: bool) -> int:
        n = max(0, min(n, self._n))
        if n == 0:
            return 0
        f = min(CROSSFADE_FRAMES, self._n - n) if crossfade else 0
        if f > 0:
            old = self._copy_out(self._r, f)                  # natural continuation
            new_pos = (self._r + n) % self._cap
            new = self._copy_out(new_pos, f)                  # audio after the cut
            ramp = np.linspace(0.0, 1.0, f, dtype=np.float32)[:, None]
            self._copy_in(new_pos, old * (1.0 - ramp) + new * ramp)
        self._r = (self._r + n) % self._cap
        self._n -= n
        return n

    # -- public API
    def clear(self) -> None:
        with self._cv:
            self._r = 0
            self._n = 0

    def write(self, data: np.ndarray) -> None:
        n = len(data)
        if n == 0:
            return
        with self._cv:
            if n >= self._cap:
                data = data[-self._cap:]
                n = len(data)
            overflow = self._n + n - self._cap
            if overflow > 0:          # consumer stalled: discard oldest audio
                self._drop_locked(overflow, crossfade=False)
                self.overflows += 1
            self._copy_in((self._r + self._n) % self._cap, data)
            self._n += n
            self._cv.notify()

    def prepend_silence(self, n: int) -> None:
        """Insert n frames of silence at the read position (adds delay)."""
        with self._cv:
            n = max(0, min(n, self._cap - self._n))
            if n == 0:
                return
            self._r = (self._r - n) % self._cap
            self._copy_in(self._r, np.zeros((n, CHANNELS), dtype=np.float32))
            self._n += n

    def drop(self, n: int, crossfade: bool = True) -> int:
        """Discard the next n frames (removes delay), crossfading the seam."""
        with self._cv:
            return self._drop_locked(n, crossfade)

    def repeat(self, n: int) -> int:
        """Replay the next n frames twice (adds delay without a silent gap).

        The seam between the copy and the original is crossfaded.  Falls back
        to inserting silence if too little audio is buffered."""
        with self._cv:
            n = max(0, min(n, self._cap - self._n))
            f = CROSSFADE_FRAMES
            if n == 0:
                return 0
            if self._n < n + f:
                self._r = (self._r - n) % self._cap
                self._copy_in(self._r, np.zeros((n, CHANNELS), dtype=np.float32))
                self._n += n
                return n
            seg = self._copy_out(self._r, n)
            cont = self._copy_out((self._r + n) % self._cap, f)   # what would follow the copy
            orig = self._copy_out(self._r, f)
            ramp = np.linspace(0.0, 1.0, f, dtype=np.float32)[:, None]
            self._copy_in(self._r, cont * (1.0 - ramp) + orig * ramp)
            self._r = (self._r - n) % self._cap
            self._copy_in(self._r, seg)
            self._n += n
            return n

    def read(self, n: int, timeout: float) -> tuple[np.ndarray, int]:
        """Return (n frames, number of silence frames padded in).

        Waits up to `timeout` for n frames.  If they do not arrive, the frames
        that are there are returned padded with silence, so the caller never
        starves its output device."""
        deadline = time.monotonic() + timeout
        with self._cv:
            while self._n < n:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cv.wait(remaining)
            take = min(n, self._n)
            out = self._copy_out(self._r, take) if take else None
            self._r = (self._r + take) % self._cap
            self._n -= take
        if take == n:
            return out, 0
        pad = np.zeros((n, CHANNELS), dtype=np.float32)
        if take:
            pad[:take] = out
        return pad, n - take


# ---------------------------------------------------------------- devices
@dataclass(frozen=True)
class DeviceInfo:
    name: str
    id: str
    is_default: bool = False

    @property
    def is_vb_cable(self) -> bool:
        return VB_CABLE_NAME.lower() in self.name.lower()


def _default_backend():
    import soundcard  # imported lazily so tests can run without it
    suppress_soundcard_warnings()
    return soundcard


# ---------------------------------------------------------------- resampler
_TAPS = 16
_HALF = _TAPS // 2
_PHASES = 256


def _make_sinc_table() -> np.ndarray:
    """Kaiser-windowed sinc kernels for _PHASES+1 fractional offsets."""
    frac = np.arange(_PHASES + 1, dtype=np.float64)[:, None] / _PHASES
    x = (np.arange(_TAPS)[None, :] - (_HALF - 1)) - frac      # tap distance to the point
    beta = 8.0
    arg = np.clip(1.0 - (x / _HALF) ** 2, 0.0, None)
    window = np.i0(beta * np.sqrt(arg)) / np.i0(beta)
    kernel = np.sinc(x) * window
    kernel /= kernel.sum(axis=1, keepdims=True)
    return kernel.astype(np.float32)


_SINC = _make_sinc_table()


class DriftResampler:
    """Streams audio at a playback-speed ratio very close to 1.

    ratio = input frames consumed per output frame.  At ratio 1 with an integer
    read position the 16-tap windowed-sinc kernel is an exact pass-through, so
    audio is untouched until a correction is actually needed."""

    def __init__(self):
        self.buf = np.zeros((_HALF - 1, CHANNELS), dtype=np.float32)   # history
        self.t = float(_HALF - 1)          # read position inside buf

    def frames_needed(self, n_out: int, ratio: float) -> int:
        last = self.t + (n_out - 1) * ratio
        return max(0, int(np.floor(last)) + _HALF + 1 - len(self.buf))

    def buffered(self) -> float:
        return len(self.buf) - self.t

    def feed(self, data: np.ndarray) -> None:
        self.buf = np.concatenate((self.buf, data)) if len(data) else self.buf

    def process(self, n_out: int, ratio: float) -> np.ndarray:
        pos = self.t + np.arange(n_out, dtype=np.float64) * ratio
        i = np.floor(pos).astype(np.int64)
        phase = (pos - i) * _PHASES
        p0 = np.floor(phase).astype(np.int64)
        a = (phase - p0).astype(np.float32)[:, None]
        kernel = _SINC[p0] * (1.0 - a) + _SINC[np.minimum(p0 + 1, _PHASES)] * a  # (n, taps)
        idx = i[:, None] + (np.arange(_TAPS) - (_HALF - 1))[None, :]
        short = int(idx[-1, -1]) + 1 - len(self.buf)
        if short > 0:                       # never index past the data we have
            self.buf = np.concatenate((self.buf, np.zeros((short, CHANNELS), np.float32)))
        taps = self.buf[idx]                                                  # (n, taps, ch)
        out = np.einsum("nt,ntc->nc", kernel, taps, optimize=False).astype(np.float32)
        t_next = self.t + n_out * ratio
        keep_from = int(np.floor(t_next)) - (_HALF - 1)
        self.buf = self.buf[keep_from:]
        self.t = t_next - keep_from
        # snap tiny float error so ratio 1 stays an exact pass-through
        if abs(self.t - round(self.t)) < 1e-9:
            self.t = float(round(self.t))
        return out


# ---------------------------------------------------------------- targets
class TargetStream:
    """One output device fed from its own FIFO by its own thread."""

    def __init__(self, engine: "AudioEngine", name: str, delay_ms: int, volume: float):
        self.engine = engine
        self.name = name
        self._delay_ms = int(delay_ms)
        self._volume = float(volume)
        self.fifo = FrameFifo()
        self.active = False            # True while the device is open and playing
        self.status = "Starting…"
        self.underrun_frames = 0
        self.dropped_frames = 0
        self.repeated_frames = 0
        self.dropouts = 0              # times the FIFO ran dry while audio was playing
        self.ratio = 1.0               # current playback-speed correction
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"play:{name}", daemon=True)

    # live parameters (read by the playback thread on every block)
    @property
    def delay_ms(self) -> int:
        return self._delay_ms

    @delay_ms.setter
    def delay_ms(self, value: int) -> None:
        self._delay_ms = int(max(0, min(MAX_DELAY_MS, value)))

    @property
    def volume(self) -> float:
        return self._volume

    @volume.setter
    def volume(self, value: float) -> None:
        self._volume = float(max(0.0, min(1.0, value)))

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def join(self, timeout: float) -> None:
        if self._thread.is_alive():
            self._thread.join(timeout)

    def push(self, block: np.ndarray) -> None:
        if self.active:
            self.fifo.write(block)

    # -- thread body
    def _run(self) -> None:
        com = _com_init_thread()
        _boost_audio_thread()
        try:
            while not self._stop.is_set():
                speaker = self.engine.find_speaker(self.name)
                if speaker is None:
                    self.status = "Disconnected – retrying…"
                    self._stop.wait(RETRY_SECONDS)
                    continue
                try:
                    with speaker.player(samplerate=SAMPLE_RATE, channels=CHANNELS,
                                        blocksize=PLAYER_BUFFER_FRAMES) as player:
                        self._play_loop(player)
                except Exception as exc:  # device vanished, driver error, …
                    if self._stop.is_set():
                        break
                    log.warning("target %r failed: %r", self.name, exc)
                    if self.engine.find_speaker(self.name) is None:
                        self.status = "Disconnected – retrying…"
                    else:
                        self.status = f"Device error ({type(exc).__name__}) – retrying…"
                finally:
                    self.active = False
                    self.fifo.clear()
                self._stop.wait(RETRY_SECONDS)
        finally:
            self.active = False
            self.status = "Stopped"
            _com_uninit_thread(com)

    def _play_loop(self, player) -> None:
        fifo = self.fifo
        device_frames = int(getattr(player, "buffersize", PLAYER_BUFFER_FRAMES) or PLAYER_BUFFER_FRAMES)
        device_frames = max(BLOCK_FRAMES, min(device_frames, SAMPLE_RATE // 2))
        engine = self.engine
        applied = (self._delay_ms + engine.buffer_ms) * FRAMES_PER_MS

        # Pre-fill: the device buffer is filled from the first frames we read,
        # so add its size on top of delay + safety buffer.  The FIFO then
        # settles at `applied`, and total latency = delay + a common constant.
        fifo.clear()
        fifo.prepend_silence(applied + device_frames)
        self.active = True
        self.status = "Playing"
        log.info("target %r playing (device buffer %d frames)", self.name, device_frames)

        # soundcard's play() busy-waits (1 ms sleeps) while the device buffer is
        # full; sleeping until a block fits first keeps CPU use low.
        free_frames = getattr(player, "_render_available_frames", None)

        resampler = DriftResampler()
        ratio = 1.0
        level_avg = None
        alpha = BLOCK_FRAMES / (SAMPLE_RATE * LEVEL_SMOOTHING_S)
        reads = -WARMUP_READS              # ignore the start-up transient
        last_big = 0                       # let the level average settle first
        was_playing_audio = False
        while not self._stop.is_set():
            wanted = (self._delay_ms + engine.buffer_ms) * FRAMES_PER_MS
            if wanted != applied:                     # live delay / buffer change
                if wanted - applied > MAX_REPEAT_FRAMES:
                    fifo.prepend_silence(wanted - applied)   # big jump: a clean gap
                elif wanted > applied:
                    # small step (e.g. auto buffer raise): replay a few ms with a
                    # crossfade instead of inserting a gap that would be audible
                    self.repeated_frames += fifo.repeat(wanted - applied)
                else:
                    fifo.drop(applied - wanted)
                if level_avg is not None:             # the FIFO moved with the target
                    level_avg += wanted - applied
                applied = wanted

            # Wait for audio only as long as the device still has some queued;
            # insert silence just before it would actually run dry.
            timeout = READ_TIMEOUT_S
            if free_frames is not None:
                free = free_frames()
                if free < BLOCK_FRAMES:          # sleep until a block fits (low CPU)
                    time.sleep((BLOCK_FRAMES - free) / SAMPLE_RATE)
                    free = BLOCK_FRAMES
                queued_s = (device_frames - free) / SAMPLE_RATE
                timeout = max(0.002, queued_s - DRY_MARGIN_S)
            need = resampler.frames_needed(BLOCK_FRAMES, ratio)
            data, padded = fifo.read(need, timeout) if need else (np.zeros((0, CHANNELS), np.float32), 0)
            resampler.feed(data)
            block = resampler.process(BLOCK_FRAMES, ratio)
            reads += 1
            if padded:
                self.underrun_frames += padded
                if was_playing_audio and reads > 0:   # audible break
                    self.dropouts += 1
                    engine._on_dropout(self)
            was_playing_audio = bool(block.size) and float(np.abs(block[::4]).max()) > SIGNAL_THRESHOLD

            # ---- drift correction: steer the playback speed, smoothly
            level = len(fifo) + resampler.buffered()
            excess = level - applied
            if excess > HARD_TOLERANCE_FRAMES:        # way off (e.g. after a stall)
                got = fifo.drop(int(excess))
                self.dropped_frames += got
                if level_avg is not None:
                    level_avg -= got
            elif reads > 0:
                level_avg = level if level_avg is None else level_avg + (level - level_avg) * alpha
                error = level_avg - applied
                if abs(error) > BIG_ERROR_FRAMES and reads - last_big >= BIG_HOLDOFF_READS:
                    n = int(min(abs(error), BIG_STEP_MAX_FRAMES))
                    if error > 0:
                        got = fifo.drop(n)
                        self.dropped_frames += got
                        level_avg -= got
                    else:
                        got = fifo.repeat(n)
                        self.repeated_frames += got
                        level_avg += got
                    last_big = reads
                    error = level_avg - applied
                ratio = 1.0 + max(-MAX_RATIO_DEVIATION,
                                  min(MAX_RATIO_DEVIATION, error / (SAMPLE_RATE * CORRECTION_TIME_S)))
            self.ratio = ratio

            vol = self._volume
            if vol != 1.0:
                block = block * np.float32(vol)
            player.play(block)


# ---------------------------------------------------------------- engine
class AudioEngine:
    def __init__(self, backend=None):
        self._backend = backend
        self._lock = threading.RLock()
        self._targets: dict[str, TargetStream] = {}
        self._targets_snapshot: tuple[TargetStream, ...] = ()
        self._capture_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.source_name: str | None = None
        self.capture_status = "Stopped"
        self.level = 0.0               # peak of the latest captured block (0..1)
        self.running = False
        self._buffer_ms = DEFAULT_BUFFER_MS
        self.auto_buffer = True
        self._last_raise = 0.0
        self.capture_max_gap_ms = 0.0  # longest wait for loopback data (stats)

    @property
    def buffer_ms(self) -> int:
        return self._buffer_ms

    @buffer_ms.setter
    def buffer_ms(self, value: int) -> None:
        self._buffer_ms = int(max(MIN_BUFFER_MS, min(MAX_BUFFER_MS, value)))

    def _on_dropout(self, target: "TargetStream") -> None:
        now = time.monotonic()
        log.info("dropout on %r (buffer %d ms, total dropouts %d)",
                 target.name, self._buffer_ms, target.dropouts)
        if self.auto_buffer and now - self._last_raise >= AUTO_BUFFER_COOLDOWN_S \
                and self._buffer_ms < MAX_BUFFER_MS:
            self._last_raise = now
            self.buffer_ms = self._buffer_ms + AUTO_BUFFER_STEP_MS
            log.info("auto buffer raised to %d ms", self._buffer_ms)

    # -- backend / devices
    @property
    def backend(self):
        if self._backend is None:
            self._backend = _default_backend()
        return self._backend

    def list_speakers(self) -> list[DeviceInfo]:
        sc = self.backend
        try:
            default = sc.default_speaker()
            default_id = str(default.id) if default is not None else None
        except Exception:
            default_id = None
        devices = []
        for spk in sc.all_speakers():
            devices.append(DeviceInfo(name=spk.name, id=str(spk.id),
                                      is_default=(str(spk.id) == default_id)))
        return devices

    def default_speaker_name(self) -> str | None:
        try:
            spk = self.backend.default_speaker()
            return spk.name if spk is not None else None
        except Exception:
            return None

    def vb_cable_installed(self, devices: list[DeviceInfo] | None = None) -> bool:
        devices = self.list_speakers() if devices is None else devices
        return any(d.is_vb_cable for d in devices)

    def find_speaker(self, name: str):
        try:
            speakers = self.backend.all_speakers()
        except Exception as exc:
            log.debug("all_speakers failed: %s", exc)
            return None
        for spk in speakers:
            if spk.name == name:
                return spk
        for spk in speakers:            # tolerate being given an id
            if str(spk.id) == name:
                return spk
        return None

    def find_loopback(self, name: str):
        spk = self.find_speaker(name)
        if spk is None:
            return None
        try:
            mics = self.backend.all_microphones(include_loopback=True)
        except Exception as exc:
            log.debug("all_microphones failed: %s", exc)
            return None
        loopbacks = [m for m in mics if getattr(m, "isloopback", False)]
        for m in loopbacks:
            if str(m.id) == str(spk.id):
                return m
        for m in loopbacks:
            if m.name == spk.name:
                return m
        return None

    # -- control
    def start(self, source_name: str, targets: list[tuple[str, int, float]]) -> None:
        """targets: list of (device name, delay ms, volume 0..1)."""
        with self._lock:
            if self.running:
                self.stop()
            if not source_name:
                raise ValueError("Choose a source device.")
            names = [t[0] for t in targets]
            if source_name in names:
                raise ValueError("The source device cannot also be a target "
                                 "(it would feed back into itself).")
            if not targets:
                raise ValueError("Tick at least one target device.")
            self.source_name = source_name
            # Hand the GIL between threads more often (default 5 ms) so the
            # audio threads are never kept waiting long.
            sys.setswitchinterval(0.002)
            self._last_raise = 0.0
            self._stop.clear()
            self.running = True
            for name, delay_ms, volume in targets:
                self._add_target_locked(name, delay_ms, volume)
            self._capture_thread = threading.Thread(target=self._capture_run,
                                                    name="capture", daemon=True)
            self._capture_thread.start()
            log.info("engine started: source=%r targets=%r", source_name, names)

    def stop(self, timeout: float = 2.0) -> None:
        with self._lock:
            if not self.running:
                return
            self.running = False
            self._stop.set()
            targets = list(self._targets.values())
            for t in targets:
                t.stop()
            self._targets.clear()
            self._targets_snapshot = ()
            capture = self._capture_thread
            self._capture_thread = None
        deadline = time.monotonic() + timeout
        if capture is not None and capture.is_alive():
            capture.join(max(0.0, deadline - time.monotonic()))
        for t in targets:
            t.join(max(0.05, deadline - time.monotonic()))
        self.capture_status = "Stopped"
        self.level = 0.0
        log.info("engine stopped")

    def _add_target_locked(self, name: str, delay_ms: int, volume: float) -> None:
        if name in self._targets:
            return
        t = TargetStream(self, name, delay_ms, volume)
        self._targets[name] = t
        self._targets_snapshot = tuple(self._targets.values())
        t.start()

    def add_target(self, name: str, delay_ms: int, volume: float) -> None:
        with self._lock:
            if not self.running:
                return
            if name == self.source_name:
                raise ValueError("The source device cannot also be a target.")
            self._add_target_locked(name, delay_ms, volume)

    def remove_target(self, name: str) -> None:
        with self._lock:
            t = self._targets.pop(name, None)
            self._targets_snapshot = tuple(self._targets.values())
        if t is not None:
            t.stop()

    def set_delay(self, name: str, delay_ms: int) -> None:
        t = self._targets.get(name)
        if t is not None:
            t.delay_ms = delay_ms

    def set_volume(self, name: str, volume: float) -> None:
        t = self._targets.get(name)
        if t is not None:
            t.volume = volume

    def target_status(self, name: str) -> str | None:
        t = self._targets.get(name)
        return t.status if t is not None else None

    def target_dropouts(self, name: str) -> int:
        t = self._targets.get(name)
        return t.dropouts if t is not None else 0

    def targets(self) -> tuple[TargetStream, ...]:
        return self._targets_snapshot

    # -- capture thread
    def _capture_run(self) -> None:
        com = _com_init_thread()
        _boost_audio_thread()
        try:
            while not self._stop.is_set():
                mic = self.find_loopback(self.source_name)
                if mic is None:
                    self.capture_status = "Source device not found – retrying…"
                    self.level = 0.0
                    self._stop.wait(RETRY_SECONDS)
                    continue
                try:
                    recorder = mic.recorder(samplerate=SAMPLE_RATE, channels=CHANNELS,
                                            blocksize=RECORDER_BUFFER_FRAMES)
                    _relax_silence_detection(recorder)
                    with recorder as rec:
                        self.capture_status = "Capturing"
                        log.info("capturing loopback of %r", self.source_name)
                        self._capture_loop(rec)
                except Exception as exc:
                    if self._stop.is_set():
                        break
                    log.warning("capture failed: %r", exc)
                    self.capture_status = f"Source error ({exc}) – retrying…"
                    self.level = 0.0
                self._stop.wait(RETRY_SECONDS)
        finally:
            _com_uninit_thread(com)

    def _capture_loop(self, rec) -> None:
        last = time.monotonic()
        stats_since = last
        max_gap = 0.0
        while not self._stop.is_set():
            data = _as_stereo(rec.record(numframes=BLOCK_FRAMES))
            now = time.monotonic()
            max_gap = max(max_gap, now - last)
            last = now
            if len(data):
                self.level = float(np.abs(data).max())
            for t in self._targets_snapshot:
                t.push(data)
            if now - stats_since >= 10.0:           # periodic diagnostics in the log
                self.capture_max_gap_ms = max_gap * 1000
                log.info("stats: capture max gap %.0f ms, buffer %d ms | %s",
                         max_gap * 1000, self._buffer_ms,
                         ", ".join(f"{t.name}: {t.dropouts} dropouts, fifo {len(t.fifo) / FRAMES_PER_MS:.0f} ms"
                                   for t in self._targets_snapshot))
                stats_since = now
                max_gap = 0.0
