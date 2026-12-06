"""Long stress test (about 60 s). Run with:  RUN_SOAK=1 python -m pytest -q -s tests/test_soak.py

Everything at once: a bursty (VB-Cable-like) source, two outputs whose clocks
drift in opposite directions, a Bluetooth disconnect and reconnect, and live
delay / volume / target changes.  Checks that no thread ever raises, sync is
restored, nothing breaks up once settled and stop() cleans every thread up."""

import os
import threading
import time

import numpy as np
import pytest

import audio_engine as ae
from test_engine import FakeBackend, FakeSpeaker, mean_latency, _gaps

pytestmark = pytest.mark.skipif(not os.environ.get("RUN_SOAK"), reason="set RUN_SOAK=1")


def test_soak(monkeypatch):
    monkeypatch.setattr(ae, "RETRY_SECONDS", 0.5)
    errors = []
    old_hook = threading.excepthook
    threading.excepthook = lambda args: errors.append(args)
    try:
        src = FakeSpeaker("CABLE Input (VB-Audio Virtual Cable)")
        src.burst_frames, src.late_s = 1920, 0.030
        aux = FakeSpeaker("Headphones (Realtek Audio)", rate=1.0003)   # 300 ppm fast
        bt = FakeSpeaker("Speaker (JBL Flip 5 Stereo)", rate=0.9997)   # 300 ppm slow
        spare = FakeSpeaker("Speakers (Realtek Audio)")
        backend = FakeBackend([src, aux, bt, spare])
        engine = ae.AudioEngine(backend)
        engine.start(src.name, [(aux.name, 150, 1.0), (bt.name, 0, 1.0)])

        time.sleep(10)
        engine.set_volume(aux.name, 0.7)
        engine.set_delay(aux.name, 180)                 # live delay changes
        time.sleep(3)
        engine.set_delay(aux.name, 160)
        engine.add_target(spare.name, 40, 0.5)          # live add
        time.sleep(4)
        bt.connected = False                            # Bluetooth switched off
        time.sleep(3)
        assert engine.target_status(bt.name).startswith("Disconnected")
        assert engine.target_status(aux.name) == "Playing"
        bt.connected = True                             # … and back on
        time.sleep(4)
        assert engine.target_status(bt.name) == "Playing"
        engine.remove_target(spare.name)                # live remove
        engine.set_volume(aux.name, 1.0)

        time.sleep(16)                                  # settle after all of that
        tb = {t.name: t for t in engine.targets()}
        snap = {n: (t.dropouts, t.dropped_frames, t.repeated_frames) for n, t in tb.items()}
        t_settled = time.monotonic()
        time.sleep(20)                                  # 20 s of steady playback
        for n, t in tb.items():
            now = (t.dropouts, t.dropped_frames, t.repeated_frames)
            print(f"{n}: settled {snap[n]} -> end {now}, ratio {t.ratio:.6f}")
            assert now == snap[n], f"{n} broke up / was cut during steady playback"
        assert _gaps(aux, t_settled) == 0 and _gaps(bt, t_settled) == 0

        t = time.monotonic()
        lat_aux = mean_latency(engine, backend, aux, t - 3, t)
        lat_bt = mean_latency(engine, backend, bt, t - 3, t)
        print(f"final latency aux {lat_aux*1000:.1f} ms, bt {lat_bt*1000:.1f} ms, buffer {engine.buffer_ms} ms")
        assert lat_aux - lat_bt == pytest.approx(0.160, abs=0.010)

        engine.stop()
        time.sleep(0.3)
        left = [th.name for th in threading.enumerate() if th.name.startswith(("play:", "capture"))]
        assert not left, f"threads still running after stop: {left}"
        assert not errors, f"thread exceptions: {[e.exc_value for e in errors]}"
    finally:
        threading.excepthook = old_hook
