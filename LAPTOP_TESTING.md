# Real-device testing handoff

This file is for a Claude Code session running **on the user's Windows laptop**,
which has the real audio devices. The project was built and tested in a cloud
session that had no sound hardware. Everything in this file can be checked
except how it behaves with real devices, which is what remains to do.

## Where things stand
- Repo: `Mayur0174/2-in-1`, branch `ccr-e7869b03-yumspx` (PR #1 into `main`).
- App: DualAudio, which plays Windows system audio on several outputs at once
  with a delay per output. Code is in `audio_engine.py`, `gui.py`,
  `settings.py`, `main.py` and `cli_test.py`. README.md explains the design.
- Tests: `python -m pytest -q tests`. 20 tests with simulated devices check
  delay accuracy, drift, bursty sources, reconnects and resampler quality. A
  60 s stress test runs with `RUN_SOAK=1`. All pass in the cloud and on the
  GitHub Windows runner.
- GitHub Actions (`.github/workflows/build.yml`) builds DualAudio.exe,
  DualAudio-CLI-Test.exe and DualAudio-Setup.exe on every push.

## Problems the user reported, and the fixes so far
1. **Breaking sound in Synced mode (VB-Cable).** VB-Cable delivers loopback
   audio in bursts. A 0 ms-delay target had only a 10 ms reserve and ran dry.
   - Fix: a shared safety buffer (default 60 ms, auto-raised by 20 ms per
     dropout).
   - Silence is now inserted only when the device is about to run dry.
   - Audio threads use MMCSS "Pro Audio" priority.
   - soundcard is stopped from inserting zeros for loopback gaps under 200 ms.
2. **Sound quality degraded.** The old drift correction cut or replayed 10 ms
   chunks every 1 to 2 s with a bursty source.
   - Fix: drift correction is now resampling, a 16-tap Kaiser-windowed sinc
     with at most a 0.2 % speed change. It is bit-exact at ratio 1, with
     91 dB SNR at maximum correction.
   - Offsets of 15 ms or more (only after a real dropout or stall) are removed
     once with a crossfade.

Not yet confirmed on real hardware: whether both problems are actually gone,
and real CPU use (the target is under 3 %).

## The user's setup
- Windows laptop with wired aux/3.5 mm headphones and a Bluetooth speaker,
  plus VB-Audio Virtual Cable.
- **Synced mode:** "CABLE Input" is the Windows default output. In DualAudio,
  Source = CABLE Input, Targets = aux + Bluetooth "Stereo" device (not
  "Hands-Free"), with aux delay about 150 ms.

## What to do
1. Check the environment:
   - `git pull` on branch `ccr-e7869b03-yumspx`.
   - Install Python 3.12 if it is missing.
   - `py -3.12 -m venv .venv`, `.venv\Scripts\activate`,
     `pip install -r requirements-dev.txt`, then `python -m pytest -q tests`.
2. Check the devices:
   - `python cli_test.py` lists the outputs. Confirm that CABLE Input, the aux
     and the Bluetooth **Stereo** device are there.
   - Check each device's sample rate in Control Panel → Sound → Properties →
     Advanced. Recommend 48000 Hz everywhere.
3. Test the capture path alone:
   - `python cli_test.py <CABLE#> <BT#> 20` while music plays. The user
     listens and reports.
4. Run the app from source: `python main.py`. Set up Synced mode as above and
   have the user play music for 3 minutes.
5. Watch the log at `%APPDATA%\DualAudio\dualaudio.log`. Every 10 s a `stats:`
   line gives:
   - `capture max gap`: how bursty VB-Cable is,
   - the safety buffer in use,
   - dropouts and FIFO level for each output.

   `dropout on …` and `auto buffer raised …` lines show breakups.
6. Measure objectively, without relying only on the user's ears. Write a small
   script with `soundcard` that records the **loopback of each target device**
   (aux and Bluetooth) while DualAudio plays a known test signal, for example
   a 1 kHz sine or clicks, through CABLE Input. Then check:
   - gaps or zero runs (breakups),
   - discontinuities, e.g. a high-pass filter followed by peak detection
     (cuts or clicks),
   - THD+N of the sine against the source (quality),
   - the offset between the two outputs (sync).

   Note: a Bluetooth device's loopback is captured before Bluetooth's own
   latency, so it can't measure the acoustic delay. For that, use the clap
   test by ear.
7. Measure CPU use with Task Manager or `psutil` while 2 outputs play.
8. If problems remain, tune `audio_engine.py`: the buffer constants,
   `PLAYER_BUFFER_FRAMES`, `DRY_MARGIN_S`, `CORRECTION_TIME_S`,
   `BIG_ERROR_FRAMES` and `SILENCE_DETECT_S`.
   - Keep or extend the tests in `tests/test_engine.py`, and add a regression
     test for each real-world problem you find (the fake backend can simulate
     burst sizes, lateness and clock drift).
   - Then commit, push, and let GitHub Actions build new .exe files.

## Notes
- Don't change the core design (one capture thread, one FIFO and playback
  thread per target, resampling drift correction) without a measured reason.
- The source device must never also be a target. The GUI and the engine both
  enforce this.
- Packaged exe: `build.bat` locally, or download the GitHub Actions artifact
  "DualAudio-windows".
