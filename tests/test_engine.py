"""Engine tests with simulated audio devices (no hardware needed).

Each fake output device consumes audio in real time at its own clock rate, and
the fake loopback produces a ramp signal whose sample value is its frame
index.  That lets the tests measure the exact end-to-end latency per target.

Run:  python -m pytest -q tests
"""

import os
import sys
import threading
import time

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import audio_engine as ae  # noqa: E402
from audio_engine import AudioEngine, FrameFifo  # noqa: E402

SR = ae.SAMPLE_RATE


# ------------------------------------------------------------------ fakes
class FakePlayer:
    def __init__(self, spk, blocksize):
        self.spk = spk
        self.buffersize = blocksize
        self.log = []          # (play time of first frame, data)

    def __enter__(self):
        if not self.spk.connected:
            raise RuntimeError("device not available")
        self.t_last = time.monotonic()
        self.written = 0
        self.played = 0.0
        self.spk.sessions.append(self)
        return self

    def __exit__(self, *exc):
        return False

    def _advance(self):
        now = time.monotonic()
        self.played = min(self.written, self.played + (now - self.t_last) * SR * self.spk.rate)
        self.t_last = now
        return now

    def _render_available_frames(self):      # same private hook soundcard has
        if not self.spk.connected:
            raise RuntimeError("AUDCLNT_E_DEVICE_INVALIDATED")
        self._advance()
        return int(self.buffersize - (self.written - self.played))

    def play(self, data):
        n = len(data)
        while True:
            if not self.spk.connected:
                raise RuntimeError("AUDCLNT_E_DEVICE_INVALIDATED")
            now = self._advance()
            if self.written - self.played + n <= self.buffersize:
                break
            time.sleep(0.001)
        start = now + (self.written - self.played) / (SR * self.spk.rate)
        self.log.append((start, np.array(data, dtype=np.float32)))
        self.written += n


class FakeSpeaker:
    def __init__(self, name, rate=1.0):
        self.name = name
        self.id = "id-" + name
        self.rate = rate
        self.connected = True
        self.sessions = []

    def player(self, samplerate, channels, blocksize):
        return FakePlayer(self, blocksize)


class FakeRecorder:
    def __init__(self, mic):
        self.mic = mic

    def __enter__(self):
        self.mic.t0 = time.monotonic()
        self.produced = 0
        return self

    def __exit__(self, *exc):
        return False

    def record(self, numframes):
        while (time.monotonic() - self.mic.t0) * SR * self.mic.rate < self.produced + numframes:
            time.sleep(0.001)
        k = np.arange(self.produced, self.produced + numframes, dtype=np.float32)
        self.produced += numframes
        return np.stack([k, k], axis=1)


class FakeLoopback:
    def __init__(self, spk):
        self.name = spk.name
        self.id = spk.id
        self.isloopback = True
        self.rate = spk.rate
        self.t0 = None

    def recorder(self, samplerate, channels, blocksize):
        return FakeRecorder(self)


class FakeBackend:
    def __init__(self, speakers):
        self.speakers = speakers
        self.loopbacks = {}

    def all_speakers(self):
        return [s for s in self.speakers if s.connected]

    def default_speaker(self):
        return self.speakers[0]

    def all_microphones(self, include_loopback=False):
        if not include_loopback:
            return []
        out = []
        for s in self.all_speakers():
            lb = self.loopbacks.setdefault(s.id, FakeLoopback(s))
            out.append(lb)
        return out


def latencies(engine, backend, spk, since=0.0):
    """List of (wall time, latency seconds) for non-silent blocks."""
    mic = backend.loopbacks[backend.speakers[0].id]
    res = []
    for sess in spk.sessions:
        for start, data in list(sess.log):
            k = data[:, 0]
            nz = np.nonzero(k)[0]
            if len(nz) == 0:
                continue
            i = nz[0]
            play_t = start + i / (SR * spk.rate)
            cap_t = mic.t0 + float(k[i]) / (SR * mic.rate)
            if play_t >= since:
                res.append((play_t, play_t - cap_t))
    return res


def mean_latency(engine, backend, spk, t_from, t_to):
    vals = [lat for t, lat in latencies(engine, backend, spk) if t_from <= t <= t_to]
    assert vals, f"no audio reached {spk.name}"
    return float(np.median(vals))


@pytest.fixture
def rig():
    src = FakeSpeaker("CABLE Input (VB-Audio Virtual Cable)")
    aux = FakeSpeaker("Headphones (Realtek Audio)")
    bt = FakeSpeaker("Speaker (JBL Flip Stereo)")
    backend = FakeBackend([src, aux, bt])
    engine = AudioEngine(backend)
    yield engine, backend, src, aux, bt
    engine.stop()


# ------------------------------------------------------------------ FIFO
def test_fifo_wraparound_and_order():
    f = FrameFifo(capacity=1000)
    out = []
    counter = 0
    for _ in range(50):
        blk = np.arange(counter, counter + 300, dtype=np.float32)[:, None].repeat(2, 1)
        counter += 300
        f.write(blk)
        got, pad = f.read(300, timeout=0)
        assert pad == 0
        out.append(got[:, 0])
    assert np.array_equal(np.concatenate(out), np.arange(counter, dtype=np.float32))


def test_fifo_underrun_pads_silence():
    f = FrameFifo(capacity=1000)
    f.write(np.ones((100, 2), np.float32))
    t = time.monotonic()
    got, pad = f.read(480, timeout=0.02)
    assert pad == 380 and time.monotonic() - t >= 0.015
    assert np.all(got[:100] == 1) and np.all(got[100:] == 0)


def test_fifo_prepend_and_drop_crossfade():
    f = FrameFifo(capacity=10000)
    f.write(np.ones((1000, 2), np.float32))
    f.prepend_silence(200)
    assert len(f) == 1200
    got, _ = f.read(200, timeout=0)
    assert np.all(got == 0)
    f2 = FrameFifo(capacity=10000)
    ramp = np.arange(2000, dtype=np.float32)[:, None].repeat(2, 1)
    f2.write(ramp)
    assert f2.drop(500) == 500
    got, _ = f2.read(1500, timeout=0)
    # first frame continues where we were (0), then fades into 500+…
    assert got[0, 0] == pytest.approx(0.0)
    f_ = ae.CROSSFADE_FRAMES
    assert np.all(got[f_:, 0] == np.arange(500 + f_, 2000))
    assert np.all(np.diff(got[:f_ + 1, 0]) > 0)          # smooth, monotonic seam


def test_fifo_overflow_discards_oldest():
    f = FrameFifo(capacity=1000)
    f.write(np.zeros((800, 2), np.float32))
    f.write(np.ones((500, 2), np.float32))
    assert len(f) == 1000 and f.overflows == 1
    got, _ = f.read(1000, timeout=0)
    assert np.all(got[-500:] == 1)


# ------------------------------------------------------------------ engine
def test_source_cannot_be_target(rig):
    engine, backend, src, aux, bt = rig
    with pytest.raises(ValueError):
        engine.start(src.name, [(src.name, 0, 1.0)])
    with pytest.raises(ValueError):
        engine.start(src.name, [])
    assert not engine.running


def test_list_and_vbcable(rig):
    engine, *_ = rig
    devs = engine.list_speakers()
    assert [d.is_default for d in devs] == [True, False, False]
    assert engine.vb_cable_installed(devs)


def test_relative_delay_is_accurate(rig):
    engine, backend, src, aux, bt = rig
    t0 = time.monotonic()
    engine.start(src.name, [(aux.name, 200, 1.0), (bt.name, 0, 1.0)])
    time.sleep(2.5)
    lat_aux = mean_latency(engine, backend, aux, t0 + 1.0, t0 + 2.5)
    lat_bt = mean_latency(engine, backend, bt, t0 + 1.0, t0 + 2.5)
    print(f"latency aux={lat_aux*1000:.1f} ms bt={lat_bt*1000:.1f} ms")
    assert lat_aux - lat_bt == pytest.approx(0.200, abs=0.012)
    assert lat_bt < 0.075                     # added latency stays small
    assert engine.target_status(aux.name) == "Playing"


def test_live_delay_and_volume_changes(rig):
    engine, backend, src, aux, bt = rig
    t0 = time.monotonic()
    engine.start(src.name, [(aux.name, 0, 1.0)])
    time.sleep(1.2)
    base = mean_latency(engine, backend, aux, t0 + 0.5, t0 + 1.2)
    engine.set_delay(aux.name, 300)
    time.sleep(1.2)
    t1 = time.monotonic()
    after_up = mean_latency(engine, backend, aux, t1 - 0.6, t1)
    engine.set_delay(aux.name, 50)
    time.sleep(1.2)
    t2 = time.monotonic()
    after_down = mean_latency(engine, backend, aux, t2 - 0.6, t2)
    print(f"base={base*1000:.1f} up={after_up*1000:.1f} down={after_down*1000:.1f}")
    assert after_up - base == pytest.approx(0.300, abs=0.012)
    assert after_down - base == pytest.approx(0.050, abs=0.012)
    engine.set_volume(aux.name, 0.5)
    time.sleep(0.3)
    sess = aux.sessions[-1]
    _, data = sess.log[-1]
    k = data[:, 0]
    assert np.allclose(k[1:] - k[:-1], 0.5)   # ramp step halves with volume 0.5


def test_drift_correction_keeps_sync(rig):
    engine, backend, src, aux, bt = rig
    aux.rate = 1.004        # device clock 0.4 % fast  (exaggerated drift)
    bt.rate = 0.996         # device clock 0.4 % slow
    t0 = time.monotonic()
    engine.start(src.name, [(aux.name, 150, 1.0), (bt.name, 0, 1.0)])
    time.sleep(8.0)
    early_aux = mean_latency(engine, backend, aux, t0 + 0.5, t0 + 1.5)
    early_bt = mean_latency(engine, backend, bt, t0 + 0.5, t0 + 1.5)
    late_aux = mean_latency(engine, backend, aux, t0 + 6.5, t0 + 8.0)
    late_bt = mean_latency(engine, backend, bt, t0 + 6.5, t0 + 8.0)
    print(f"aux {early_aux*1000:.1f}->{late_aux*1000:.1f}  bt {early_bt*1000:.1f}->{late_bt*1000:.1f}")
    # uncorrected, 8 s of 0.4 % drift would be 32 ms each way (64 ms apart)
    assert abs(late_aux - early_aux) < 0.025
    assert abs(late_bt - early_bt) < 0.025
    assert (late_aux - late_bt) == pytest.approx(0.150, abs=0.030)
    tb = {t.name: t for t in engine.targets()}
    assert tb[bt.name].dropped_frames > 0           # slow device: audio was trimmed
    assert tb[aux.name].repeated_frames > 0         # fast device: audio was stretched


def test_disconnect_and_auto_reconnect(rig, monkeypatch):
    monkeypatch.setattr(ae, "RETRY_SECONDS", 0.3)
    engine, backend, src, aux, bt = rig
    engine.start(src.name, [(aux.name, 0, 1.0), (bt.name, 100, 1.0)])
    time.sleep(0.8)
    assert engine.target_status(bt.name) == "Playing"
    bt.connected = False
    time.sleep(0.6)
    assert engine.target_status(bt.name).startswith("Disconnected")
    assert engine.target_status(aux.name) == "Playing"     # others keep playing
    bt.connected = True
    time.sleep(2.0)
    assert engine.target_status(bt.name) == "Playing"
    assert len(bt.sessions) == 2
    t = time.monotonic()
    lat_aux = mean_latency(engine, backend, aux, t - 0.5, t)
    lat_bt = mean_latency(engine, backend, bt, t - 0.5, t)
    assert lat_bt - lat_aux == pytest.approx(0.100, abs=0.015)   # sync restored


def test_add_remove_target_live_and_clean_stop(rig):
    engine, backend, src, aux, bt = rig
    engine.start(src.name, [(aux.name, 0, 1.0)])
    time.sleep(0.3)
    engine.add_target(bt.name, 0, 1.0)
    time.sleep(0.5)
    assert engine.target_status(bt.name) == "Playing"
    engine.remove_target(bt.name)
    assert engine.target_status(bt.name) is None
    before = threading.active_count()
    engine.stop()
    time.sleep(0.2)
    assert not engine.running
    assert threading.active_count() <= before - 1
    assert not [t for t in threading.enumerate() if t.name.startswith(("play:", "capture"))]
