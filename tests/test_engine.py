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
sys.path.insert(0, os.path.dirname(__file__))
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

    def _available(self):
        frames = (time.monotonic() - self.mic.t0) * SR * self.mic.rate
        b = self.mic.burst_frames
        if not b:
            return frames
        # virtual-cable-like delivery: audio arrives in bursts of b frames,
        # each burst up to `late_s` late (deterministic pseudo-random).
        late = self.mic.late_s * SR * self.mic.rate
        n = int(frames // b)
        while n > 0 and (n * b + late * ((n * 7919) % 100) / 100.0) > frames:
            n -= 1
        return n * b

    def record(self, numframes):
        while self._available() < self.produced + numframes:
            time.sleep(0.001)
        k = np.arange(self.produced, self.produced + numframes, dtype=np.float32) + 1.0
        self.produced += numframes
        return np.stack([k, k], axis=1)


class FakeLoopback:
    def __init__(self, spk):
        self.name = spk.name
        self.id = spk.id
        self.isloopback = True
        self.rate = spk.rate
        self.t0 = None
        self.burst_frames = getattr(spk, "burst_frames", 0)
        self.late_s = getattr(spk, "late_s", 0.0)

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
            cap_t = mic.t0 + float(k[i] - 1.0) / (SR * mic.rate)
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
    assert lat_bt < 0.150                     # delay + 60 ms buffer + 60 ms device buffer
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
    d = np.diff(k.astype(np.float64))
    assert abs(d.mean() - 0.5) < 0.005 and np.abs(d - 0.5).max() < 0.05   # step halves at volume 0.5


def test_drift_correction_keeps_sync(rig):
    engine, backend, src, aux, bt = rig
    aux.rate = 1.001        # device clock 0.1 % fast (real devices: ~0.003-0.03 %)
    bt.rate = 0.999         # device clock 0.1 % slow
    t0 = time.monotonic()
    engine.start(src.name, [(aux.name, 150, 1.0), (bt.name, 0, 1.0)])
    time.sleep(8.0)
    early_aux = mean_latency(engine, backend, aux, t0 + 0.5, t0 + 1.5)
    early_bt = mean_latency(engine, backend, bt, t0 + 0.5, t0 + 1.5)
    late_aux = mean_latency(engine, backend, aux, t0 + 6.5, t0 + 8.0)
    late_bt = mean_latency(engine, backend, bt, t0 + 6.5, t0 + 8.0)
    print(f"aux {early_aux*1000:.1f}->{late_aux*1000:.1f}  bt {early_bt*1000:.1f}->{late_bt*1000:.1f}")
    # uncorrected, the latency would grow/shrink by 1 ms per second
    assert abs(late_aux - early_aux) < 0.015
    assert abs(late_bt - early_bt) < 0.015
    assert (late_aux - late_bt) == pytest.approx(0.150, abs=0.015)
    tb = {t.name: t for t in engine.targets()}
    # corrected by playback speed, not by cutting or repeating audio
    assert tb[bt.name].dropped_frames == 0 and tb[aux.name].repeated_frames == 0
    assert tb[aux.name].ratio < 1.0 < tb[bt.name].ratio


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


def test_bursty_source_does_not_break_up(rig):
    """Regression: with VB-Cable as source, audio arrives in irregular bursts.
    A 0 ms-delay target used to run dry every few blocks (audible breaks)."""
    engine, backend, src, aux, bt = rig
    src.burst_frames = 1920        # 40 ms bursts …
    src.late_s = 0.030             # … each up to 30 ms late
    t0 = time.monotonic()
    engine.start(src.name, [(aux.name, 150, 1.0), (bt.name, 0, 1.0)])
    time.sleep(3.0)
    tb = {t.name: t for t in engine.targets()}
    settled = {n: t.dropouts for n, t in tb.items()}
    time.sleep(4.0)
    late = {n: tb[n].dropouts - settled[n] for n in tb}
    print(f"dropouts first 3 s={settled} next 4 s={late} buffer={engine.buffer_ms} ms")
    assert late[bt.name] == 0 and late[aux.name] == 0
    assert engine.buffer_ms <= 140
    t = time.monotonic()
    lat_aux = mean_latency(engine, backend, aux, t - 1.5, t)
    lat_bt = mean_latency(engine, backend, bt, t - 1.5, t)
    assert lat_aux - lat_bt == pytest.approx(0.150, abs=0.015)   # still in sync


def test_old_tiny_buffer_would_break_up(rig, monkeypatch):
    """Shows the bug the fix addresses: a 10 ms reserve with a bursty source."""
    engine, backend, src, aux, bt = rig
    src.burst_frames = 1920
    src.late_s = 0.030
    # the old configuration: 10 ms reserve, 40 ms device buffer, fixed 15 ms wait
    monkeypatch.setattr(ae, "MIN_BUFFER_MS", 10)
    monkeypatch.setattr(ae, "PLAYER_BUFFER_FRAMES", 1920)
    monkeypatch.setattr(ae, "DRY_MARGIN_S", 0.025)
    engine.auto_buffer = False
    engine.buffer_ms = 10
    engine.start(src.name, [(bt.name, 0, 1.0)])
    time.sleep(3.0)
    assert engine.targets()[0].dropouts >= 3


def test_auto_buffer_grows_for_very_jittery_source(rig, monkeypatch):
    monkeypatch.setattr(ae, "AUTO_BUFFER_COOLDOWN_S", 0.5)
    engine, backend, src, aux, bt = rig
    src.burst_frames = 4800        # 100 ms bursts …
    src.late_s = 0.080             # … up to 80 ms late: too much for 60 ms
    engine.start(src.name, [(aux.name, 120, 1.0), (bt.name, 0, 1.0)])
    time.sleep(5.0)
    tb = {t.name: t for t in engine.targets()}
    before = tb[bt.name].dropouts
    raised = engine.buffer_ms
    time.sleep(3.0)
    print(f"buffer {raised} ms, dropouts while settling {before}, after {tb[bt.name].dropouts - before}")
    assert raised > ae.DEFAULT_BUFFER_MS
    assert tb[bt.name].dropouts - before == 0
    t = time.monotonic()
    lat_aux = mean_latency(engine, backend, aux, t - 1.5, t)
    lat_bt = mean_latency(engine, backend, bt, t - 1.5, t)
    assert lat_aux - lat_bt == pytest.approx(0.120, abs=0.020)


def _gaps(spk, since):
    """Count silent frames inserted into the ramp signal after `since`."""
    n = 0
    for sess in spk.sessions:
        started = False
        for start, data in list(sess.log):
            k = data[:, 0]
            if not started:
                nz = np.nonzero(k)[0]
                if len(nz) == 0:
                    continue
                started = True
                k = k[nz[0]:]
            if start >= since:
                n += int(np.count_nonzero(k == 0))
    return n


def test_auto_raise_does_not_gap_healthy_outputs(rig, monkeypatch):
    """Raising the shared buffer must not insert silence into outputs that
    were playing fine (it replays a few ms with a crossfade instead)."""
    monkeypatch.setattr(ae, "AUTO_BUFFER_COOLDOWN_S", 0.3)
    engine, backend, src, aux, bt = rig
    engine.start(src.name, [(aux.name, 200, 1.0), (bt.name, 0, 1.0)])
    time.sleep(1.5)
    t1 = time.monotonic()
    for _ in range(3):                       # three auto raises: 60 -> 120 ms
        engine._on_dropout(engine.targets()[1])
        time.sleep(0.5)
    assert engine.buffer_ms == 120
    time.sleep(0.5)
    assert _gaps(aux, t1) == 0
    assert _gaps(bt, t1) == 0
    tb = {t.name: t for t in engine.targets()}
    assert tb[aux.name].repeated_frames >= 3 * 20 * 48
    t = time.monotonic()
    lat_aux = mean_latency(engine, backend, aux, t - 0.4, t)
    lat_bt = mean_latency(engine, backend, bt, t - 0.4, t)
    assert lat_aux - lat_bt == pytest.approx(0.200, abs=0.015)   # sync unchanged


# ------------------------------------------------------------------ audio quality
def _run_resampler(signal, ratio, block=480):
    rs = ae.DriftResampler()
    pos, out = 0, []
    while pos + 2000 < len(signal):
        need = rs.frames_needed(block, ratio)
        rs.feed(signal[pos:pos + need])
        pos += need
        out.append(rs.process(block, ratio))
    return np.concatenate(out)


def test_resampler_is_exact_passthrough_at_ratio_1():
    rng = np.random.default_rng(1)
    x = rng.uniform(-1, 1, (48000, 2)).astype(np.float32)
    y = _run_resampler(x, 1.0)
    assert np.array_equal(y, x[:len(y)])     # bit-identical: audio untouched


@pytest.mark.parametrize("ratio", [1.0 + ae.MAX_RATIO_DEVIATION, 1.0 - ae.MAX_RATIO_DEVIATION, 1.000137])
def test_resampler_quality_at_max_correction(ratio):
    """Even at the largest speed correction the output is a clean sine (SNR > 70 dB)."""
    sr, f = ae.SAMPLE_RATE, 3000.0
    n = np.arange(sr * 2)
    x = np.stack([np.sin(2 * np.pi * f * n / sr)] * 2, axis=1).astype(np.float32)
    y = _run_resampler(x, ratio)[:, 0].astype(np.float64)
    k = np.arange(len(y))
    ideal = np.sin(2 * np.pi * f * (k * ratio) / sr)
    seg = slice(2000, len(y) - 2000)
    noise = y[seg] - ideal[seg]
    snr = 10 * np.log10(np.mean(ideal[seg] ** 2) / np.mean(noise ** 2))
    print(f"ratio {ratio:.6f}: SNR {snr:.1f} dB")
    assert snr > 70


def test_bursty_source_plays_without_cuts(rig):
    """Regression for 'sound quality downgraded': the old drift correction cut or
    replayed 10 ms chunks every 1-2 s with a bursty source. Now nothing is cut."""
    engine, backend, src, aux, bt = rig
    src.burst_frames = 1920
    src.late_s = 0.030
    engine.start(src.name, [(aux.name, 150, 1.0), (bt.name, 0, 1.0)])
    time.sleep(4.0)            # at most one crossfaded top-up while settling
    first = {t.name: (t.dropped_frames, t.repeated_frames, t.dropouts) for t in engine.targets()}
    time.sleep(8.0)
    for t in engine.targets():
        now = (t.dropped_frames, t.repeated_frames, t.dropouts)
        print(t.name, first[t.name], now, f"ratio {t.ratio:.6f}")
        assert now == first[t.name]              # nothing cut, replayed or dropped out
        assert first[t.name][0] + first[t.name][1] <= 50 * 48
        assert abs(t.ratio - 1.0) < 0.001
