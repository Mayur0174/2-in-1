# DualAudio

Play your laptop's system audio on **two or more outputs at the same time**, for
example wired aux/3.5 mm headphones **and** a Bluetooth speaker, with a delay
setting for each output so they stay in sync.

- Windows 10/11, 64-bit
- Single portable `DualAudio.exe` (no install needed), or `DualAudio-Setup.exe`
  (per-user installer with Start-menu shortcut, no admin rights)
- Captures with WASAPI loopback, 48 kHz stereo float, 10 ms blocks

---

## 1. Install

**Option A: installer (recommended).** Run `DualAudio-Setup.exe`, then click
through Next. It installs to `%LOCALAPPDATA%\Programs\DualAudio`, adds Start-menu
and desktop shortcuts and can optionally start DualAudio when you sign in.
Uninstall it from *Settings → Apps*.

**Option B: portable.** Put `DualAudio.exe` anywhere, e.g. your Desktop, and
double-click it.

> Windows SmartScreen may say *"Windows protected your PC"* because the exe is
> not code-signed. Click **More info → Run anyway**. See
> [Troubleshooting](#6-troubleshooting) for antivirus warnings.

Settings are saved automatically to `%APPDATA%\DualAudio\settings.json`, and
a log goes to `%APPDATA%\DualAudio\dualaudio.log`.

---

## 2. First check: is loopback working? (CLI test)

`DualAudio-CLI-Test.exe` (also in the Start menu as *DualAudio loopback test*)
is a tiny console tool that confirms loopback capture works on your machine.

1. Open a Command Prompt in the folder that holds it.
2. `DualAudio-CLI-Test.exe` lists your output devices with numbers, e.g.
   ```
   [0] Speakers (Realtek(R) Audio)  <- Windows default
   [1] Headphones (Realtek(R) Audio)
   [2] Speaker (JBL Flip 5 Stereo)
   ```
3. Start some music, then run `DualAudio-CLI-Test.exe 0 2 20` (source 0 →
   target 2, for 20 s).
4. You should hear the music on the Bluetooth speaker as well, and the level
   bar should move. If so, loopback works and the GUI will too.

---

## 3. The two modes

### Simple mode (no extra software)
| Setting | Value |
|---|---|
| Windows default output | your aux / headphones / laptop speakers |
| DualAudio **Source** | the same device (marked *Windows default*) |
| DualAudio **Targets** | ☑ your Bluetooth speaker |

The aux plays natively, as it always does, and DualAudio mirrors the audio to
Bluetooth. **Bluetooth will lag a little** (usually 100 to 300 ms), because
Bluetooth itself is slow. In this mode the aux cannot be delayed, so the lag
can't be fully fixed. It is fine for different rooms, but not for side by side.

### Synced mode (perfect sync, uses the free VB-Audio Virtual Cable)
1. Install **VB-Audio Virtual Cable**: <https://vb-audio.com/Cable/>
   (download, unzip, right-click `VBCABLE_Setup_x64.exe` → *Run as
   administrator* → *Install Driver*, then reboot).
2. Windows *Settings → System → Sound → Output*: choose **CABLE Input** as the
   default output. Windows sound now goes into the virtual cable and you
   hear nothing until DualAudio runs. That is expected.
3. In DualAudio:

| Setting | Value |
|---|---|
| **Source** | `CABLE Input (VB-Audio Virtual Cable)` |
| **Targets** | ☑ aux/headphones **and** ☑ Bluetooth speaker |
| Aux delay | about 150 ms to start, then tune (see below) |
| Bluetooth delay | 0 ms |

Both outputs are now driven by DualAudio, so the aux can be delayed to match
Bluetooth exactly. The app detects whether VB-Cable is installed and shows a
download link if it isn't. It also warns you if CABLE Input is selected as
the source but isn't the Windows default yet.

To go back to normal, set your speakers/headphones as the Windows default output
again.

> The source device can never also be ticked as a target. That would feed the
> audio back into itself. DualAudio greys that device out.

---

## 4. Tuning the delay by ear (clap test)

1. Put both outputs near you, and use Synced mode.
2. Play a sharp, repeating sound, e.g. search YouTube for *"metronome 60 bpm"*
   or *"clap test"*.
3. While it plays, move the **aux delay** slider:
   - You hear **two clicks** ("click-click"), aux first: **increase** the aux delay.
   - You hear two clicks, Bluetooth first: **decrease** the aux delay (or add
     delay to Bluetooth instead).
   - The clicks merge into **one solid click**: done.
4. Use the **− / +** buttons for 5 ms fine steps. Typical values: 120 to 250 ms
   for Bluetooth speakers and headphones, more for some cheap speakers.

All changes apply instantly while running and are remembered for next time.
Volume sliders (0 to 100 %) balance a loud speaker against quieter headphones.

---

## 5. Using the app

- **Source**: the output whose sound is captured (the Windows default is marked).
- **Targets**: tick each output to play on, with its own **Delay** (0 to 1000 ms) and **Volume**.
- **Start / Stop**, **Refresh devices** (after plugging in or pairing a device).
- **Input level**: shows whether audio is being captured.
- **Safety buffer** (default 60 ms, **Auto** on): extra audio kept ready for
  every output, so irregular input never makes an output run dry. VB-Cable
  delivers audio in bursts, so this matters in Synced mode. With Auto on, the
  buffer goes up by 20 ms whenever an output drops out, and the new value is
  remembered. It is the same for all outputs, so it never affects sync.
- Each output shows how many **dropouts** (breaks) it has had since Start.
- **Start capturing automatically on launch**: combine it with the installer's
  "start when I sign in" option for a set-and-forget setup.
- Status per device: *Playing*, or *Disconnected, retrying…* when a Bluetooth
  device is switched off or out of range. It resumes by itself when the
  device comes back. Devices you used before but that aren't connected right
  now stay in the list as *(not connected)*.

---

## 6. Troubleshooting

**Antivirus / SmartScreen flags the exe.** Apps packed with PyInstaller are a
common false positive, because the exe unpacks Python into a temp folder at
start. The app has no network code and only touches audio devices and
`%APPDATA%\DualAudio`. Allow it in your antivirus, or build it yourself from
source (see below) so it matches the code in this repo.

**Bluetooth sounds mono, muffled or like a phone call.** Windows is using the
**Hands-Free (HFP)** profile, which is meant for calls. Every Bluetooth audio
device appears twice:
- `Headset (… Hands-Free AG Audio)`: mono, low quality. **Don't use this one.**
- `Headphones (… Stereo)` / `Speaker (… Stereo)`: the **A2DP** high-quality
  profile. **Pick this one.**

DualAudio shows a warning next to Hands-Free devices. If only the Hands-Free
device appears, close apps that use the microphone (Teams, Discord, Zoom). In
*Control Panel → Sound → Recording* you can disable the Bluetooth headset
microphone, and in *Devices and Printers → your device → Properties →
Services* you can untick *Handsfree Telephony* to force A2DP.

**No sound on any output in Synced mode.** Make sure DualAudio is *Running*,
the source is *CABLE Input* and CABLE Input is the Windows default output. The
input level bar must move while music plays.

**Echo or doubled sound in Simple mode.** Don't tick the aux device as a target
when it's also the source (the app prevents this), and check that no other
"listen to this device" option is enabled in Windows Sound settings.

**Sound breaks up or stutters (especially in Synced mode with VB-Cable).**
1. Keep **Auto** ticked next to *Safety buffer*, or drag the buffer up (100 to
   150 ms) until the dropout counter next to each device stops rising. The
   buffer doesn't affect sync.
2. Use the same sample rate everywhere. In *Control Panel → Sound*, open
   **Properties → Advanced** for *CABLE Input* (Playback tab), for your aux and
   for your Bluetooth device, and choose **2 channel, 24 bit, 48000 Hz** (or
   16 bit, 48000 Hz) for each.
3. Pick the *Stereo* Bluetooth device, not *Hands-Free*.
4. Close CPU-heavy apps. A weak Bluetooth signal also causes dropouts, which no
   software can fix.

Every 10 s the log (`%APPDATA%\DualAudio\dualaudio.log`) records the longest
gap in the captured audio, the buffer size and the dropouts per output. Send
those lines when you report a problem.

**Sync drifts over time.** DualAudio corrects clock drift automatically (it
keeps each output within a few ms of its set delay). If the sync is
consistently off, re-tune the delay. Re-connecting a Bluetooth device can
change its latency slightly.

**Still stuck?** Look at `%APPDATA%\DualAudio\dualaudio.log`.

---

## 7. Building from source

Requirements: Windows 10/11 64-bit, Python 3.10 to 3.13 from python.org
(Python 3.12 recommended).

```bat
build.bat
```

This creates `.venv`, installs `requirements-dev.txt`, runs the engine tests,
then builds into `dist\`:
- `DualAudio.exe`: the GUI app (PyInstaller `--onefile --windowed`, with icon)
- `DualAudio-CLI-Test.exe`: the loopback test
- `DualAudio-Setup.exe`: installer, only if [Inno Setup 6](https://jrsoftware.org/isdl.php) is installed

Run from source without building: `pip install -r requirements.txt` then
`python main.py`.

The GitHub Actions workflow `.github/workflows/build.yml` builds the same files
on a Windows runner for every push and uploads them as the `DualAudio-windows`
artifact.

### Project layout
| File | Purpose |
|---|---|
| `audio_engine.py` | Capture thread, per-target FIFOs and playback threads, delay, drift correction, reconnect |
| `gui.py` | tkinter user interface |
| `settings.py` | JSON settings in `%APPDATA%\DualAudio` |
| `main.py` | Entry point (logging, single-instance guard, `--selftest`) |
| `cli_test.py` | Minimal loopback mirror test |
| `tests/test_engine.py` | Engine tests with simulated devices (delay accuracy, drift, reconnect) |
| `installer/DualAudio.iss` | Inno Setup installer script |

### How the engine works
- One thread captures 10 ms blocks from the source's WASAPI loopback and writes
  each into a separate FIFO for every target.
- Each target has its own thread that plays from its FIFO. The device's own
  clock paces it, because `play()` waits for buffer space.
- **Delay**: the FIFO is pre-filled with silence. Its steady level *is* the delay,
  accurate to the sample. A live change inserts silence or skips audio, with a
  short crossfade.
- **Drift correction by resampling**: each output's playback speed is nudged
  by at most 0.2 % (3.5 cents, inaudible) so its FIFO level, averaged over
  about 2 s, stays on target. Nothing is cut or repeated. A 16-tap
  windowed-sinc resampler keeps it clean: bit-identical when no correction is
  needed, and a 91 dB signal-to-noise ratio at the maximum correction. Only
  after a real dropout or a stall (an offset of 15 ms or more) is the offset
  removed at once, with a crossfade. An empty FIFO never blocks: silence is
  played instead.
- When nothing is playing, Windows delivers no loopback data. soundcard
  substitutes silence, and the playback threads also pad with silence, so the
  outputs keep running and stay in sync.
- The added latency beyond your delay is the safety buffer (60 ms by default)
  plus a 60 ms device buffer, about 120 ms, and the same for every output.
  Silence is only inserted when the device is truly about to run dry.
- Audio threads are registered with Windows MMCSS ("Pro Audio") for real-time
  scheduling priority.
