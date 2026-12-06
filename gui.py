"""DualAudio tkinter GUI."""

from __future__ import annotations

import logging
import math
import os
import sys
import tkinter as tk
import webbrowser
from tkinter import ttk

import settings as settings_mod
from audio_engine import (MAX_BUFFER_MS, MAX_DELAY_MS, MIN_BUFFER_MS, VB_CABLE_URL,
                          AudioEngine, DeviceInfo)

log = logging.getLogger("dualaudio.gui")

APP_TITLE = "DualAudio"
DEFAULT_TAG = "  (Windows default)"
MISSING_TAG = "  (not connected)"

GREEN = "#1a7f37"
ORANGE = "#b35900"
RED = "#c62828"
GREY = "#666666"
BLUE = "#0b62d6"

SIMPLE_HELP = (
    "SIMPLE MODE – Source = your headphones / aux (the Windows default output). "
    "Tick your Bluetooth speaker as a target. The aux keeps playing natively and "
    "DualAudio mirrors the sound to Bluetooth. Bluetooth will lag a little behind; "
    "that cannot be fully fixed in this mode."
)
SYNCED_HELP = (
    "SYNCED MODE – Install the free VB-Audio Virtual Cable and set \"CABLE Input\" "
    "as the Windows default output. Source = CABLE Input, tick BOTH the aux and the "
    "Bluetooth device, then raise the aux delay (typically 100–300 ms) until both "
    "sound like one."
)


def resource_path(rel: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


def _geometry_on_screen(geometry: str, root: tk.Tk) -> bool:
    """True if a saved 'WxH+X+Y' window would be (mostly) visible."""
    import re
    m = re.fullmatch(r"(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)", geometry.strip())
    if not m:
        return False
    try:
        w, h, x, y = (int(v.replace("+-", "-").lstrip("+")) for v in m.groups())
        sw = root.winfo_vrootwidth() or root.winfo_screenwidth()
        sh = root.winfo_vrootheight() or root.winfo_screenheight()
    except Exception:
        return False
    return 300 <= w <= sw + 50 and 300 <= h <= sh + 50 and -w // 2 < x < sw - 100 and 0 <= y < sh - 100


class Link(tk.Label):
    def __init__(self, master, text, command, **kw):
        super().__init__(master, text=text, fg=BLUE, cursor="hand2", **kw)
        self.bind("<Button-1>", lambda _e: command())


class ScrollFrame(ttk.Frame):
    """A vertically scrollable frame (self.inner holds the content)."""

    def __init__(self, master, height=220):
        super().__init__(master)
        self.canvas = tk.Canvas(self, highlightthickness=0, height=height)
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas)
        self._win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vsb.pack(side="right", fill="y")
        self.inner.bind("<Configure>", lambda _e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._win, width=e.width))
        self.canvas.bind("<Enter>", lambda _e: self.canvas.bind_all("<MouseWheel>", self._wheel))
        self.canvas.bind("<Leave>", lambda _e: self.canvas.unbind_all("<MouseWheel>"))

    def _wheel(self, event):
        if self.inner.winfo_reqheight() > self.canvas.winfo_height():
            self.canvas.yview_scroll(int(-event.delta / 120), "units")


class TargetRow:
    """Checkbox + status + delay slider + volume slider for one output device."""

    def __init__(self, app: "App", parent, device: DeviceInfo | None, name: str,
                 cfg: settings_mod.TargetSettings, row: int):
        self.app = app
        self.name = name
        self.connected = device is not None
        self.cfg = cfg
        self.enabled = tk.BooleanVar(value=cfg.enabled)
        self.delay = tk.IntVar(value=cfg.delay_ms)
        self.volume = tk.IntVar(value=cfg.volume)

        frame = ttk.Frame(parent, padding=(4, 6))
        frame.grid(row=row, column=0, sticky="ew")
        frame.columnconfigure(1, weight=1)
        frame.columnconfigure(5, weight=1)
        self.frame = frame

        label = name + ("" if self.connected else MISSING_TAG)
        if device is not None and device.is_default:
            label += DEFAULT_TAG
        head = ttk.Frame(frame)
        head.grid(row=0, column=0, columnspan=8, sticky="ew")
        self.check = ttk.Checkbutton(head, text=label, variable=self.enabled,
                                     command=self._on_toggle)
        self.check.pack(side="left")
        self.status = tk.Label(head, text="", fg=GREY, anchor="e")
        self.status.pack(side="right")

        self.hint = tk.Label(frame, text="", fg=ORANGE, anchor="w", justify="left")
        if "hands-free" in name.lower() or "hands free" in name.lower():
            self.hint.configure(text="⚠ Hands-Free profile = mono, low quality. "
                                     "Pick the \"Stereo\" / A2DP device instead.")
            self.hint.grid(row=1, column=0, columnspan=8, sticky="w", padx=(22, 0))

        ttk.Label(frame, text="Delay").grid(row=2, column=0, sticky="w", padx=(22, 4))
        self.delay_scale = ttk.Scale(frame, from_=0, to=MAX_DELAY_MS, orient="horizontal",
                                     command=self._on_delay_scale)
        self.delay_scale.set(cfg.delay_ms)
        self.delay_scale.grid(row=2, column=1, sticky="ew")
        self.delay_label = ttk.Label(frame, width=8, anchor="e")
        self.delay_label.grid(row=2, column=2, sticky="e")
        ttk.Button(frame, text="−", width=2, command=lambda: self._nudge(-5)).grid(row=2, column=3, padx=(4, 0))
        ttk.Button(frame, text="+", width=2, command=lambda: self._nudge(+5)).grid(row=2, column=4, padx=(2, 12))

        ttk.Label(frame, text="Volume").grid(row=2, column=5, sticky="e", padx=(0, 4))
        self.volume_scale = ttk.Scale(frame, from_=0, to=100, orient="horizontal",
                                      command=self._on_volume_scale, length=130)
        self.volume_scale.set(cfg.volume)
        self.volume_scale.grid(row=2, column=6, sticky="ew")
        self.volume_label = ttk.Label(frame, width=5, anchor="e")
        self.volume_label.grid(row=2, column=7, sticky="e")

        ttk.Separator(parent, orient="horizontal").grid(row=row + 1, column=0, sticky="ew")
        self._update_labels()
        self.is_source = False

    # -- helpers
    def _update_labels(self):
        self.delay_label.configure(text=f"{self.delay.get()} ms")
        self.volume_label.configure(text=f"{self.volume.get()} %")

    def set_is_source(self, is_source: bool):
        self.is_source = is_source
        if is_source:
            self.enabled.set(False)
            self.check.state(["disabled"])
            self.status.configure(text="selected as source", fg=GREY)
        else:
            self.check.state(["!disabled"])
            if self.status.cget("text") == "selected as source":
                self.status.configure(text="")
        self._store()

    def _store(self):
        self.cfg.enabled = bool(self.enabled.get())
        self.cfg.delay_ms = int(self.delay.get())
        self.cfg.volume = int(self.volume.get())
        self.app.schedule_save()

    # -- callbacks
    def _on_toggle(self):
        if self.is_source:
            self.enabled.set(False)
        self._store()
        self.app.on_target_toggled(self)

    def _on_delay_scale(self, value):
        v = int(round(float(value)))
        if v != self.delay.get():
            self.delay.set(v)
            self._update_labels()
            self.app.engine.set_delay(self.name, v)
            self._store()

    def _nudge(self, step):
        v = max(0, min(MAX_DELAY_MS, self.delay.get() + step))
        self.delay_scale.set(v)          # triggers _on_delay_scale
        self._on_delay_scale(v)

    def _on_volume_scale(self, value):
        v = int(round(float(value)))
        if v != self.volume.get():
            self.volume.set(v)
            self._update_labels()
            self.app.engine.set_volume(self.name, v / 100.0)
            self._store()

    def refresh_status(self, running: bool):
        if self.is_source:
            return
        if not running or not self.enabled.get():
            self.status.configure(text="" if self.connected else "not connected", fg=GREY)
            return
        st = self.app.engine.target_status(self.name) or ""
        drops = self.app.engine.target_dropouts(self.name)
        if st.startswith("Playing") and drops:
            st += f" · {drops} dropout{'s' if drops != 1 else ''}"
        if st.startswith("Playing"):
            color = GREEN
        elif st.startswith("Disconnected"):
            color = ORANGE
        else:
            color = GREY
        self.status.configure(text=st, fg=color)


class App:
    def __init__(self, root: tk.Tk, engine: AudioEngine | None = None,
                 cfg: settings_mod.Settings | None = None):
        self.root = root
        self.engine = engine or AudioEngine()
        self.cfg = cfg or settings_mod.load()
        self.engine.buffer_ms = self.cfg.buffer_ms
        self.engine.auto_buffer = self.cfg.auto_buffer
        self.rows: list[TargetRow] = []
        self.devices: list[DeviceInfo] = []
        self._source_map: dict[str, str] = {}
        self._save_job = None
        self._meter = 0.0

        root.title(APP_TITLE)
        root.minsize(700, 640)
        try:
            root.iconbitmap(default=resource_path(os.path.join("assets", "dualaudio.ico")))
        except Exception:
            pass
        if self.cfg.geometry and _geometry_on_screen(self.cfg.geometry, root):
            try:
                root.geometry(self.cfg.geometry)
            except Exception:
                pass
        else:
            root.geometry("780x830")

        self._build()
        self.refresh_devices()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._poll()
        if self.cfg.autostart:
            root.after(400, self.start)

    # ------------------------------------------------------------ layout
    def _build(self):
        root = self.root
        outer = ttk.Frame(root, padding=12)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)

        # --- help / modes
        help_box = ttk.LabelFrame(outer, text="How to use", padding=8)
        help_box.grid(row=0, column=0, sticky="ew")
        help_box.columnconfigure(0, weight=1)
        self._help_labels = []
        for i, text in enumerate((SIMPLE_HELP, SYNCED_HELP)):
            lbl = ttk.Label(help_box, text=text, justify="left", wraplength=700)
            lbl.grid(row=i, column=0, sticky="w", pady=(0, 4))
            self._help_labels.append(lbl)
        cable_row = ttk.Frame(help_box)
        cable_row.grid(row=2, column=0, sticky="w")
        self.cable_label = tk.Label(cable_row, text="", anchor="w")
        self.cable_label.pack(side="left")
        self.cable_link = Link(cable_row, "Download VB-Cable (free)", lambda: webbrowser.open(VB_CABLE_URL))
        self.cable_link.pack(side="left", padx=(8, 0))
        Link(help_box, "Open Windows Sound settings (to change the default output)",
             self._open_sound_settings).grid(row=3, column=0, sticky="w", pady=(2, 0))
        help_box.bind("<Configure>", self._rewrap)

        # --- source
        src = ttk.LabelFrame(outer, text="Source (audio is captured from this output)", padding=8)
        src.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        src.columnconfigure(0, weight=1)
        self.source_var = tk.StringVar()
        self.source_combo = ttk.Combobox(src, textvariable=self.source_var, state="readonly")
        self.source_combo.grid(row=0, column=0, sticky="ew")
        self.source_combo.bind("<<ComboboxSelected>>", lambda _e: self.on_source_changed())
        self.mode_label = tk.Label(src, text="", anchor="w", justify="left", wraplength=700)
        self.mode_label.grid(row=1, column=0, sticky="w", pady=(6, 0))

        # --- targets
        tgt = ttk.LabelFrame(outer, text="Targets (play the captured audio on these outputs)", padding=4)
        tgt.grid(row=2, column=0, sticky="nsew", pady=(10, 0))
        outer.rowconfigure(2, weight=1)
        self.targets_frame = ScrollFrame(tgt)
        self.targets_frame.pack(fill="both", expand=True)
        self.targets_frame.inner.columnconfigure(0, weight=1)

        # --- level meter
        meter_row = ttk.Frame(outer)
        meter_row.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        meter_row.columnconfigure(1, weight=1)
        ttk.Label(meter_row, text="Input level").grid(row=0, column=0, padx=(0, 8))
        self.meter = tk.Canvas(meter_row, height=14, bg="#e6e6e6", highlightthickness=1,
                               highlightbackground="#bbbbbb")
        self.meter.grid(row=0, column=1, sticky="ew")
        self._meter_bar = self.meter.create_rectangle(0, 0, 0, 14, fill="#2e9e44", width=0)

        # --- safety buffer
        buf = ttk.Frame(outer)
        buf.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        buf.columnconfigure(1, weight=1)
        ttk.Label(buf, text="Safety buffer").grid(row=0, column=0, padx=(0, 8))
        self.buffer_scale = ttk.Scale(buf, from_=MIN_BUFFER_MS, to=MAX_BUFFER_MS,
                                      orient="horizontal", command=self._on_buffer_scale)
        self.buffer_scale.grid(row=0, column=1, sticky="ew")
        self.buffer_label = ttk.Label(buf, width=7, anchor="e")
        self.buffer_label.grid(row=0, column=2)
        self.auto_buffer_var = tk.BooleanVar(value=self.cfg.auto_buffer)
        ttk.Checkbutton(buf, text="Auto (raise if the sound breaks up)",
                        variable=self.auto_buffer_var,
                        command=self._on_auto_buffer).grid(row=0, column=3, padx=(10, 0))
        ttk.Label(buf, foreground=GREY, wraplength=700, justify="left",
                  text="Extra audio kept ready for every output, so irregular input (e.g. "
                       "VB-Cable) never runs dry. Same for all outputs, so sync is not affected; "
                       "it only adds a little latency.").grid(row=1, column=0, columnspan=4,
                                                                sticky="w", pady=(2, 0))
        self.buffer_scale.set(self.engine.buffer_ms)
        self.buffer_label.configure(text=f"{self.engine.buffer_ms} ms")

        # --- controls
        ctl = ttk.Frame(outer)
        ctl.grid(row=5, column=0, sticky="ew", pady=(10, 0))
        self.start_btn = ttk.Button(ctl, text="▶  Start", width=12, command=self.toggle)
        self.start_btn.pack(side="left")
        ttk.Button(ctl, text="Refresh devices", command=self.refresh_devices).pack(side="left", padx=(8, 0))
        self.autostart_var = tk.BooleanVar(value=self.cfg.autostart)
        ttk.Checkbutton(ctl, text="Start capturing automatically on launch",
                        variable=self.autostart_var, command=self._on_autostart).pack(side="left", padx=(16, 0))

        self.status_label = tk.Label(outer, text="Stopped", anchor="w", fg=GREY,
                                     font=("Segoe UI", 10, "bold"))
        self.status_label.grid(row=6, column=0, sticky="ew", pady=(10, 0))

    def _rewrap(self, event):
        w = max(300, event.width - 30)
        for lbl in self._help_labels:
            lbl.configure(wraplength=w)
        self.mode_label.configure(wraplength=w)

    @staticmethod
    def _open_sound_settings():
        try:
            os.startfile("ms-settings:sound")  # type: ignore[attr-defined]
        except Exception:
            try:
                os.startfile("mmsys.cpl")  # type: ignore[attr-defined]
            except Exception:
                pass

    # ------------------------------------------------------------ devices
    def refresh_devices(self):
        try:
            self.devices = self.engine.list_speakers()
        except Exception as exc:
            log.exception("listing devices failed")
            self.devices = []
            self.set_status(f"Could not list audio devices: {exc}", RED)

        # source combobox
        self._source_map = {}
        values = []
        for d in self.devices:
            label = d.name + (DEFAULT_TAG if d.is_default else "")
            self._source_map[label] = d.name
            values.append(label)
        present = {d.name for d in self.devices}
        if self.cfg.source and self.cfg.source not in present:
            label = self.cfg.source + MISSING_TAG
            self._source_map[label] = self.cfg.source
            values.append(label)
        self.source_combo.configure(values=values)

        wanted = self.cfg.source
        if self.engine.running and self.engine.source_name:
            wanted = self.engine.source_name
        if not wanted:
            default = next((d for d in self.devices if d.is_default), None)
            wanted = default.name if default else (self.devices[0].name if self.devices else None)
        sel = next((lbl for lbl, n in self._source_map.items() if n == wanted), "")
        self.source_var.set(sel)

        # VB-Cable hint
        if self.engine.vb_cable_installed(self.devices):
            self.cable_label.configure(text="✓ VB-Audio Virtual Cable detected – Synced mode available.", fg=GREEN)
            self.cable_link.pack_forget()
        else:
            self.cable_label.configure(text="✗ VB-Audio Virtual Cable not installed (needed only for Synced mode).",
                                       fg=ORANGE)
            if not self.cable_link.winfo_ismapped():
                self.cable_link.pack(side="left", padx=(8, 0), after=self.cable_label)

        # target rows
        for child in self.targets_frame.inner.winfo_children():
            child.destroy()
        self.rows = []
        names = [(d, d.name) for d in self.devices]
        for name, tcfg in self.cfg.targets.items():
            if tcfg.enabled and name not in present:
                names.append((None, name))
        for i, (dev, name) in enumerate(names):
            self.rows.append(TargetRow(self, self.targets_frame.inner, dev, name,
                                       self.cfg.target(name), row=i * 2))
        if not names:
            ttk.Label(self.targets_frame.inner, text="No output devices found.").grid(row=0, column=0, pady=20)
        self.on_source_changed(save=False)

    def selected_source(self) -> str | None:
        return self._source_map.get(self.source_var.get())

    def on_source_changed(self, save: bool = True):
        source = self.selected_source()
        for row in self.rows:
            row.set_is_source(row.name == source)
        if save:
            self.cfg.source = source
            self.schedule_save()
        self._update_mode_hint()

    def _update_mode_hint(self):
        source = self.selected_source()
        dev = next((d for d in self.devices if d.name == source), None)
        default = next((d for d in self.devices if d.is_default), None)
        if source is None:
            self.mode_label.configure(text="Choose the device whose sound should be captured.", fg=GREY)
        elif dev is not None and dev.is_vb_cable:
            if default is not None and not default.is_vb_cable:
                self.mode_label.configure(
                    fg=ORANGE,
                    text="Synced mode – but \"CABLE Input\" is NOT the Windows default output, so nothing "
                         "will be captured. Make it the default in Windows Sound settings.")
            else:
                self.mode_label.configure(
                    fg=GREEN,
                    text="Synced mode – tick your aux/headphones AND your Bluetooth device below, "
                         "then delay the aux until both line up.")
        else:
            extra = "" if (dev is None or dev.is_default) else (
                " Note: this is not the Windows default output – only sound sent to it is captured.")
            self.mode_label.configure(
                fg=GREY,
                text="Simple mode – this device plays natively; ticked targets mirror it "
                     "(Bluetooth targets will lag slightly)." + extra)

    def on_target_toggled(self, row: TargetRow):
        if not self.engine.running:
            return
        try:
            if row.enabled.get():
                self.engine.add_target(row.name, row.delay.get(), row.volume.get() / 100.0)
            else:
                self.engine.remove_target(row.name)
        except Exception as exc:
            self.set_status(str(exc), RED)

    # ------------------------------------------------------------ control
    def toggle(self):
        if self.engine.running:
            self.stop()
        else:
            self.start()

    def start(self):
        source = self.selected_source()
        targets = [(r.name, r.delay.get(), r.volume.get() / 100.0)
                   for r in self.rows if r.enabled.get() and not r.is_source]
        if not source:
            self.set_status("Choose a source device first.", RED)
            return
        if not targets:
            self.set_status("Tick at least one target device (not the source).", RED)
            return
        try:
            self.engine.start(source, targets)
        except Exception as exc:
            log.exception("start failed")
            self.set_status(f"Error: {exc}", RED)
            return
        self.source_combo.state(["disabled"])
        self.start_btn.configure(text="■  Stop")
        self.set_status("Running", GREEN)

    def stop(self):
        self.engine.stop()
        self.source_combo.state(["!disabled"])
        self.source_combo.state(["readonly"])
        self.start_btn.configure(text="▶  Start")
        self.set_status("Stopped", GREY)

    def set_status(self, text: str, color: str = GREY):
        self.status_label.configure(text=text, fg=color)

    def _on_buffer_scale(self, value):
        v = int(round(float(value) / 5.0) * 5)
        if v != self.engine.buffer_ms or v != self.cfg.buffer_ms:
            self.engine.buffer_ms = v
            self.cfg.buffer_ms = self.engine.buffer_ms
            self.buffer_label.configure(text=f"{self.engine.buffer_ms} ms")
            self.schedule_save()

    def _on_auto_buffer(self):
        self.cfg.auto_buffer = bool(self.auto_buffer_var.get())
        self.engine.auto_buffer = self.cfg.auto_buffer
        self.schedule_save()

    def _on_autostart(self):
        self.cfg.autostart = bool(self.autostart_var.get())
        self.schedule_save()

    # ------------------------------------------------------------ periodic
    def _poll(self):
        try:
            running = self.engine.running
            # level meter (dBFS mapped to 0..1, with a falling peak)
            level = self.engine.level if running else 0.0
            db = 20 * math.log10(level) if level > 1e-6 else -120.0
            norm = max(0.0, min(1.0, (db + 60.0) / 60.0))
            self._meter = max(norm, self._meter * 0.85)
            w = self.meter.winfo_width()
            self.meter.coords(self._meter_bar, 0, 0, int(w * self._meter), 16)
            self.meter.itemconfigure(self._meter_bar,
                                     fill="#d93025" if self._meter > 0.97 else "#2e9e44")
            for row in self.rows:
                row.refresh_status(running)
            if self.engine.buffer_ms != self.cfg.buffer_ms:   # raised automatically
                self.cfg.buffer_ms = self.engine.buffer_ms
                self.buffer_scale.set(self.engine.buffer_ms)
                self.buffer_label.configure(text=f"{self.engine.buffer_ms} ms")
                self.schedule_save()
            if running:
                cap = self.engine.capture_status
                playing = sum(1 for t in self.engine.targets() if t.status.startswith("Playing"))
                total = len(self.engine.targets())
                if cap != "Capturing":
                    self.set_status(f"Running – {cap}", ORANGE)
                elif total and playing < total:
                    self.set_status(f"Running – {playing}/{total} outputs playing "
                                    f"(waiting for disconnected devices…)", ORANGE)
                else:
                    self.set_status(f"Running – capturing from \"{self.engine.source_name}\" "
                                    f"→ {total} output(s)", GREEN)
        except Exception:
            log.exception("poll failed")
        self.root.after(100, self._poll)

    def schedule_save(self):
        if self._save_job is not None:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(600, self.save_now)

    def save_now(self):
        self._save_job = None
        try:
            if self.root.state() == "normal":     # not minimized / maximized
                self.cfg.geometry = self.root.geometry()
        except Exception:
            pass
        settings_mod.save(self.cfg)

    def on_close(self):
        try:
            self.engine.stop()
        finally:
            self.save_now()
            self.root.destroy()
