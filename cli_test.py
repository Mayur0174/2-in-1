"""Tiny loopback check for DualAudio.

Lists output devices, then mirrors the system audio of one device to another
for a few seconds, printing the captured level.  Use it to confirm WASAPI
loopback works on your machine before using the GUI.

    python cli_test.py                      # list devices
    python cli_test.py SOURCE TARGET [SECONDS]
        SOURCE / TARGET: device number from the list (or part of its name)

Example (Windows default = laptop speakers/aux, mirror to Bluetooth):
    python cli_test.py 0 2 20
"""

from __future__ import annotations

import sys
import threading
import time
import warnings

import numpy as np
import soundcard as sc

warnings.filterwarnings("ignore", message=".*data discontinuity.*")

SR = 48_000
BLOCK = 480  # 10 ms


def pick(speakers, arg):
    if arg.isdigit():
        return speakers[int(arg)]
    for s in speakers:
        if arg.lower() in s.name.lower():
            return s
    raise SystemExit(f"No output device matches {arg!r}")


def list_devices():
    speakers = sc.all_speakers()
    try:
        default_id = sc.default_speaker().id
    except Exception:
        default_id = None
    print("Output devices:")
    for i, s in enumerate(speakers):
        mark = "  <- Windows default" if s.id == default_id else ""
        print(f"  [{i}] {s.name}{mark}")
    loops = [m for m in sc.all_microphones(include_loopback=True) if m.isloopback]
    print(f"\nLoopback capture endpoints found: {len(loops)}")
    return speakers


def main():
    speakers = list_devices()
    if len(sys.argv) < 3:
        print("\nTo mirror audio:  cli_test SOURCE TARGET [SECONDS]")
        if getattr(sys, "frozen", False):
            input("\nPress Enter to exit…")
        return
    src, dst = pick(speakers, sys.argv[1]), pick(speakers, sys.argv[2])
    seconds = float(sys.argv[3]) if len(sys.argv) > 3 else 15
    if src.id == dst.id:
        raise SystemExit("Source and target must be different devices.")
    mic = sc.get_microphone(id=str(src.id), include_loopback=True)
    print(f"\nCapturing  : {src.name}\nPlaying on : {dst.name}\nfor {seconds:.0f} s – play some music now.\n")

    blocks: list[np.ndarray] = []
    lock = threading.Lock()
    stop = threading.Event()
    stats = {"peak": 0.0, "blocks": 0}

    def capture():
        with mic.recorder(samplerate=SR, channels=2, blocksize=4800) as rec:
            while not stop.is_set():
                data = rec.record(numframes=BLOCK)
                stats["peak"] = max(stats["peak"], float(np.abs(data).max()))
                stats["blocks"] += 1
                with lock:
                    blocks.append(data)
                    if len(blocks) > 20:  # keep latency bounded
                        del blocks[0]

    threading.Thread(target=capture, daemon=True).start()
    silence = np.zeros((BLOCK, 2), dtype=np.float32)
    end = time.time() + seconds
    last_print = 0.0
    with dst.player(samplerate=SR, channels=2, blocksize=1920) as player:
        while time.time() < end:
            with lock:
                block = blocks.pop(0) if blocks else None
            player.play(block if block is not None else silence)
            if time.time() - last_print > 0.5:
                bar = "#" * int(min(1.0, stats["peak"]) * 40)
                print(f"\r  level |{bar:<40}| blocks captured: {stats['blocks']:6d}", end="", flush=True)
                stats["peak"] = 0.0
                last_print = time.time()
    stop.set()
    print("\n\nDone. If you heard the audio on the target and the level bar moved, loopback works.")
    if getattr(sys, "frozen", False):
        input("Press Enter to exit…")


if __name__ == "__main__":
    main()
